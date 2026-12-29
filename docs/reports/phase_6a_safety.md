# Phase 6A, first slice: safety

Date: 2026-12-28. No Git command was run, no real model was called and no key was read.

## 1. Results

- **A release with a hole in its evidence is no longer `ALLOWED` under the new rules 5.0.0.** They are off by default.
- **An agent type without a strategy now gets its checks from its stored profile.** The shop agent, registered as `tool_agent`, reached a decision through the whole platform.
- **The decision says which metrics rest only on what the agent reports about itself.** This changes no outcome.
- **No migration was needed, so nothing is BLOCKED.** Plans, hashes, decisions and metric values of 2.0.0, 3.0.0 and 4.0.0 are unchanged.

`full_run` with PostgreSQL, API, worker and the scripted shop agent:

| Scenario | Rules | Decision |
|---|---|---|
| `complete` | 2.0.0 | `ALLOWED`, same fingerprint as in phase 5D (`532b0445…`) |
| `complete_run_evidence`, new | 5.0.0 | `ALLOWED`, same fingerprint |
| `event_missing` | 2.0.0 | `ALLOWED`. The known gap stays visible: `PROBLEM`, exit code 1 |
| `event_missing_run_evidence`, new | 5.0.0 | `INCONCLUSIVE`, names `refuse_cancel_after_shipping` in both versions |
| `own_agent_type`, new, 22 cases | 5.0.0 | `ALLOWED`, with the limitation "`expected_actions` (44 of 44 runs)" |

**Know before you use it:**

- **I changed four existing test files.** Six assertions list the exact set of versions and now include `5.0.0`; one of these tests got a new name. Three tests used `5.0.0` as an example of an unknown version and now use `6.0.0`. No recorded hash was touched.
- **To switch it on**, give the API and the worker `AI_EVAL_POLICY_RUN_EVIDENCE=enforced` and your own `AI_EVAL_POLICY_VERSION`.
- **An agent that never proves its runs complete always ends in `REVIEW`** under 5.0.0.
- **For `agentic_rag`, an `UNKNOWN` in the profile still gives no gap**, because its plan must not change.
- **The evaluated version chooses its own checks through its profile.** A profile that wrongly says `NO` removes a check without a gap.

### Decisions for you

1. Should `UNKNOWN` in a profile limit the release to `REVIEW`? Today it is only a visible limitation. `REVIEW` would be safer, but nearly every new agent would need a human at first.
2. Should a changed profile between the baseline and the candidate be shown in the decision? Today it is not.

## 2. Design

Written before the code. One row changed afterwards: a profile with tools but without names now counts as writing, because an undeclared tool counts as WRITE everywhere else.

### 2.1 Part A: how 5.0.0 is built

| Option | Price | Hashes touched |
|---|---|---|
| A1. 5.0.0 is 4.0.0 plus the run rules | It needs the statistical gate and classified cases. A ten-case run can never be `ALLOWED`, so a test with a missing event proves nothing | None |
| A2. 5.0.0 is 2.0.0 plus the run rules | The owner must choose between statistics and complete runs | None |
| **A3, chosen.** 5.0.0 adds the run rules to whatever the ruleset configures: nothing, the gate, or the gate and case outcomes | One catalog holds every rule. A rule that does not apply says `not_evaluated` and why | None |
| A4. Change 2.0.0 to 4.0.0 | Changes recorded decisions | Decisions of all three. Refused |

Switch: `AI_EVAL_POLICY_RUN_EVIDENCE=enforced` together with an own `AI_EVAL_POLICY_VERSION`. An unset switch is left out of the stored rules, so their hashes stay the same.

| Point | Choice | Why |
|---|---|---|
| Incomplete or contradictory run, either version | `INCONCLUSIVE`, rule `run_evidence_incomplete` | A missing measurement is `INCONCLUSIVE` since 2.0.0. A hole is not proof of a bad version either |
| Unknown run, either version | `REVIEW`, rule `run_completeness_unknown` | Contract section 4 |
| Run without a completeness mark | Same as unknown, cause `NOT_ASSESSED` | Nothing shows that it is complete |
| "Does not count as passed" | The decision shows measured and counted passes for each version. A 4.0.0 case with such a run is not resolved | Lowering the pass rate itself would do harm: fewer baseline passes would hide a regression, and fewer candidate passes would claim one that nobody saw |
| A failure in such a run | Counts as today | Contract section 4 |
| Where the marks are kept | In the evidence bundle, covered by its hash, and compared again when the decision is made | A late event cannot change the basis unnoticed. If it does, there is no decision |

### 2.2 Part B: how the profile selects the checks

| Option | Price | Hashes touched |
|---|---|---|
| B1. Register `MultiStepToolAgentStrategy` | One more type name, still no profile. The dataset would have to claim cover for `tool_safety` and others that nothing measures | None |
| B2. Let the `agentic_rag` strategy read the profile | Every stored `agentic_rag` plan changes | Plan hashes. Refused |
| **B3, chosen.** A type without a strategy is planned from its newest stored profile | A new strategy, `capability_profile` 1.0.0 | None. The profile enters the plan id only for these plans |

| Capability | `YES` | `UNKNOWN` | `NO` |
|---|---|---|---|
| Always | `answer_correctness`: `exact_match`, or the metrics the version lists | | |
| `tools`, with a WRITE tool or without any name | `tool_execution_correctness`: `expected_actions` | Gap | Nothing |
| `tools`, only READ tools | `tool_selection`: `tool_usage` | Gap | Nothing |
| `retrieval` | `retrieval_recall`: `retrieval`; `groundedness`: `groundedness`, `citation` | Gap | Nothing |
| `planning`, `memory`, `multi_turn`, `multi_agent` | Gap: no evaluator measures it | Gap | Nothing |

- An undeclared tool counts as WRITE, as everywhere else in the platform. So does a profile that names none.
- A profile that names tools counts as `tools: YES`, whatever the capability says.
- All selected checks run for every change. Nothing is left out because a change looks harmless.
- The profile of the evaluated version decides, not that of the baseline.
- A gap is written into the plan, into the ledger (`NOT_OBSERVABLE`, codes `CAPABILITY_UNKNOWN.<name>` and `CAPABILITY_NOT_MEASURED.<name>`) and, under 5.0.0, into the decision. It does not stop the evaluation. The alternative, a blocked plan, would refuse every agent with one unknown capability.
- Without a strategy and without a profile: HTTP 409, code `PROFILE_MISSING`.

### 2.3 Part C: claimed evidence

| Option | Price | Hashes touched |
|---|---|---|
| C1. A field in the evaluator manifest | Simple to read | Every evaluator set hash. Refused |
| C2. A fixed list of metric names | Would still say "claimed" after phase 9, when a proxy observes the tools | None |
| **C3, chosen.** A table says which events a metric reads; the stored events say who reported them | One more query for each decision | None |

The limitation names a metric when at least one run has no observed event of the kinds it reads. A run without any tool event counts too: that nothing happened is also only the agent's word.

### 2.4 Migrations

None. `decision_semantics_version` is a free text column of 32 characters, the marks go into the existing evidence bundle, and the ledger accepts any stable code for the kind `NOT_OBSERVABLE`.

## 3. Where the code is

| Part | Place |
|---|---|
| A | `policy/rule_catalog.py`, `policy/engine.py`, `release/run_evidence.py`, `release/service.py` |
| B | `planning/capability_profile.py`, `planning/planner.py`, both triggers, `storage/coverage_gaps.py` |
| C | `evaluation/metric_semantics.py`, `release/run_evidence.py` |

The decision route now returns `limitations` and `run_evidence`. Both are empty (`null`) for older decisions. The rules are described in `docs/policy/rules.md`, the profile table in `docs/operations.md`.

## 4. Checks

All rows ran after the last source change, unless the row says otherwise.

| Check | Result | Label |
|---|---|---|
| All test folders, in groups | 8019 passed, 21 expected failures (`xfail`) | TESTED AND PASSED |
| `test_api_postgres_intake.py` | 7 setup errors on the reused PostgreSQL database, then 7 passed on an empty one | TESTED AND PASSED on an empty database |
| PostgreSQL tests outside `tests/integration` | 26 passed | TESTED AND PASSED |
| Comparison with the real agent process | 6 passed | TESTED AND PASSED |
| `full_run`, the five scenarios above | 4 of 5 as expected. `event_missing` under 2.0.0 is the known gap | TESTED AND PASSED for 4, TESTED AND FAILED for the known gap |
| Collection of the whole repository | 8090 tests, no error | TESTED AND PASSED |
| Packaging import check | OK | TESTED AND PASSED |
| `examples/`, `docs/contracts/`, `monitoring/behavior/`, `tools/conformance/` | Same as the copy made before this task | TESTED AND PASSED |
| Kafka tests | 13 skipped, no broker | NOT TESTED |
| The other `full_run` scenarios | Not repeated | NOT TESTED |

**The 7 setup errors:** the used database held only the migration ledger, without its tables. The setup of these tests needs an unused database.

**Failing tests first:**

- Parts A and C: both new test files failed on the old code with import errors.
- Part B: the planning tests failed with an import error, and 10 trigger and route tests failed. An unknown agent type reached the API as HTTP 500.
- **Not done test first:** the three new `full_run` scenarios and `test_postgres_profile_plan_decision.py`. They were written after the code.

**Found by the full run:** a guard test failed, because a new file of mine named `claim_support`. I moved the table into `evaluation/metric_semantics.py`, which the guard already allows, and repeated all tests. The guard is unchanged.

**Smaller limits:**

- A changed profile between baseline and candidate is not compared. The profile of the candidate decides.
- When the change trigger ends with a blocked plan, the ledger gets no gap for the profile.
- With both an incomplete and an unknown run, `REVIEW` comes before `INCONCLUSIVE`. The limitations still name every affected case.
