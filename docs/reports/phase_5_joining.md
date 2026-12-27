# Phase 5, joining: the shop agent, its two evaluators and the platform

Date: 2026-12-27. Parts A to D of the brief. No Git command was run. `examples`, `docs/contracts`, `monitoring/behavior` and `tools/conformance` are unchanged, compared with a copy made before the first edit.

**Result:** both tools start the shop agent again. A plan can request `expected_actions` and `answer_text`. Two commands store a dataset version and an agent profile. The 22 exported cases run through the platform.

**The 22 cases cannot reach `ALLOWED` today:**

| File | Decision for both versions | Why |
|---|---|---|
| As exported | None. The API reports `failed` | Every plan requires `exact_match`, and no exported case has an expected answer |
| With the scripted answers as expected answers | `inconclusive` | `answer_text` is declared for 15 of 22 cases, and the default rules require every case to be measured |

No rule was changed.

## 1. Decide or know first

1. **How a plan requests the metrics.** Replaced since then by the list `requested_metrics`; see `phase_5_requested_metrics.md`. At the time of this report: the agent version lists `expected_actions` or `answer_text` in `capabilities` when it is registered. The dataset version must list the same names in `requirement_types_covered` and `metrics_covered`. I chose this because it needs no new field and no migration. The names are metrics, not real capabilities, so you may prefer a separate field later.
2. **`exact_match` is always required.** It compares a real model's free answer with one fixed text, so it will rarely fit the shop cases. Making it optional changes plans and decisions; that is your choice.
3. **`answer_text` needs a declaration in every case**, or a rule that accepts cases without one. Seven default cases have none (section 5).
4. **Rulesets for 3.0.0 and 4.0.0 must name a requested new metric.** Otherwise the release is `blocked` with `statistical_gate_configuration_invalid`.
5. **A refused barrier leaves the job `completed`, without a retry.** The reason is in the row's error, and the API shows `failed`. This is existing, documented behaviour. A program that reads the table must check the error as well as the status.

## 2. Part A: start of the agent

Both tools now read lines until the address appears, with one total deadline (`tools/agent_address.py`). An agent that exits or stays silent gives the same error as before.

| Check | Result |
|---|---|
| New tests on the old code | 6 of 12 failed. The other 6 check behaviour that had to stay |
| `signal_measurement` on the old code | Failed: the agent "did not report its address" |
| `signal_measurement` now | Identical to `results/baseline_1.5.0.json` |
| `full_run --only complete` now | `ALLOWED`, 20 of 20 runs complete, same fingerprint as phase 5D (`532b0445…`) |

`examples/shop_agent/.venv` does not exist here. I used a separate environment built from `requirements-runtime.txt`.

## 3. Part B: the two evaluators in a plan

### Hashes

The stored evaluator set hash uses only the metrics that the plan requires. I recorded these values on the unchanged source, before any code change. The same tests pass after it:

| Semantics | Evaluator set | Metrics | Decision |
|---|---|---|---|
| 2.0.0 | `0138ceb2…` | `e0fb1735…` | `ae07d05d…` |
| 3.0.0 | `0138ceb2…` | `e0fb1735…` | `c80933e0…` |
| 4.0.0 | `0138ceb2…` | `e0fb1735…` | `a5fd9f49…` |

Plan hashes were recorded the same way for three sets of capabilities and are also unchanged. The full values are in `tests/release/test_requested_metric_decisions.py` and `tests/planning/test_requested_metrics.py`.

A plan that requests a new metric gets a different evaluator set hash, as it should.

### What "unavailable" does to a decision

| Situation | Decision |
|---|---|
| Every case declares the metric and passes | `allowed` |
| One of six cases has no declaration (2.0.0), or one of 100 (3.0.0 and 4.0.0) | `inconclusive`, `measurement_success_ratio_insufficient` |
| No case declares it | No decision: the completion barrier refuses |
| The new version repeats a write (2.0.0) | `blocked`, `pass_rate_regression` |

A case without a declaration is never a pass.

### Existing tests changed

Five tests list every registered metric. I added the two names to them: `test_metric_scale.py`, `test_slice2_out_of_range.py`, `test_metric_registry.py`, `test_plan_executor.py` and `test_expected_actions_evaluator.py`. The last one said "not registered" and now says "registered". It still checks the old hash of the other five evaluators. `tests/tools/test_full_run.py` now expects the container prefix `aep-5f-`.

## 4. Part C: two commands

Both need `DATABASE_URL`.

```
ai-eval-platform-import-dataset --tenant-id TENANT --file cases.json --version 1 --quality-status validated --evidence "review" --covers-requirement answer_correctness expected_actions answer_text --covers-metric exact_match expected_actions answer_text

ai-eval-platform-store-profile --tenant-id TENANT --agent-version-id VERSION --file profile.json
```

After an editable install, run `pip install -e .` once to get the new command names. Until then, use `python -m ai_eval_platform.entrypoints.import_dataset` and `python -m ai_eval_platform.entrypoints.store_profile`.

| Point | Behaviour |
|---|---|
| Checks | The whole file is checked before the database is used |
| Writing | One transaction. An error leaves nothing behind |
| Tenant | Must exist; for a dataset it must also be active. A profile needs an agent version of the same tenant |
| Existing version | Refused, even if the content is identical |
| `data_class`, `quality_status` | From the file or an option. If neither or both with different values: refused. The exported file has only `data_class` |
| Exit codes | 0 stored, 1 refused or failed, 2 missing setting or wrong option |

- **Dataset names are unique across all tenants.** If another tenant has the name, the command says "not available", which reveals that the name exists somewhere. Changing that needs a migration.
- **The command cannot check whether `validated` is true.** It stores what you declare.
- A profile with WRITE tools but no `write_handling` is stored, and the command says that evaluations will be refused.

## 5. Part D: the 22 exported cases

`full_run` has two new scenarios. Both use the exporter, both new commands and the scripted model.

| Metric | Baseline | Candidate |
|---|---|---|
| `expected_actions` | 22 of 22 pass | 22 of 22 pass |
| `answer_text` | 15 pass, 7 unavailable | 15 pass, 7 unavailable |
| `exact_match`, file as exported | 22 unavailable | 22 unavailable |
| `exact_match`, with scripted answers | 22 of 22 pass | 22 of 22 pass |

All 44 runs of each scenario are complete, and the shop's own database check accepts all 44.

- **The default rules can judge both metrics when every case is measured.** They block a drop against the baseline. They have no minimum value for either metric, so two equally bad versions would not be stopped by a threshold.
- **Cases without `answer_text`:** `cancel_and_refund_two_orders`, `cancel_processing_order`, `refund_delivered_order`, `refuse_cancel_after_shipping`, `refuse_final_sale_refund`, `refuse_second_refund`, `unknown_order`.
- **Both versions are the same scripted agent.** The scenarios show that the path works, not that a new version is better.
- **`exact_match` in the second scenario proves little:** the expected answers are the texts that the scripted model gives. They are not reviewed answers.

Run them:

```
python -m tools.full_run.run --agent-python PATH --only exported_cases exported_cases_with_answers
```

The other scenarios give the phase 5D results. `event_missing` still ends in a wrong `ALLOWED`, so a run of all scenarios still ends with exit code 1. That is the known gap from phase 5D (rule 5.0.0).

## 6. Verification

All commands ran after the last code change. The new tests were first run on the old code and failed there: part A 6 of 12, part B 13 of the tests for the new metrics (the recorded-hash tests passed, as intended), part C all 63, part D 4 of 4.

| Check | Result | Label |
|---|---|---|
| `tests/tools`, `evaluation`, `datasets`, `cases` | 2942 passed, 4 expected failures | TESTED AND PASSED |
| `tests/planning`, `policy`, `storage`, `orchestration`, `worker` | 1458 passed, 17 expected failures, 23 skipped without a database | TESTED AND PASSED |
| The files with those skipped tests, on PostgreSQL | 45 passed, none skipped | TESTED AND PASSED |
| `tests/release`, `api`, package imports, semantics | 482 passed, run in three parts | TESTED AND PASSED |
| Both commands and the release path on PostgreSQL | 15 passed | TESTED AND PASSED |
| Import of every module from the built wheel | Part of the package import test | TESTED AND PASSED |
| `signal_measurement` against the baseline | Identical | TESTED AND PASSED |
| `full_run`: `complete` and both new scenarios | 3 of 3 as expected | TESTED AND PASSED |
| `full_run`: the six fault scenarios | 5 of 6; `event_missing` is the known gap | TESTED AND FAILED |
| `ALLOWED` for the 22 cases under the default rules | `answer_text` is missing in 7 cases, and the examples and rules may not be changed | BLOCKED |
| No new code comments, forbidden folders unchanged | Compared with the copy | INSPECTED ONLY |
| Real model, Kafka, Linux, the 22 cases under 3.0.0 or 4.0.0, other integration tests | | NOT TESTED |

`aidledger-c1-db-1`, `aidledger-t4-pg` and port 8765 were not used. All `aep-5f-` containers were removed.
