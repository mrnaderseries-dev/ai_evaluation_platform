# R10 semantics 4.0.0 slice 1, Part D: owner decisions on Part C

Date: 2026-12-24. Workspace `/mnt/c/Users/user/ai-evaluation-platform`. No Git, no model calls, no pilot data read.
Snapshots of every modified file: `/mnt/c/Users/user/R10_2c_snapshots/partD/` (new files listed in `NEW_FILES.txt`).

## D1. Groundedness is labelled as an unvalidated `llm_judge` metric

What changed:

- New `src/ai_eval_platform/release/judge_labels.py`. `unvalidated_judge_metrics(session, evaluation_run_ids)` reads the persisted evaluation results of the decision's runs. It labels a metric when either of these holds:
  - its persisted evaluator manifest declares `engine_kind = llm_judge`;
  - the metric is in `GATEABLE_LLM_JUDGE_METRICS` (currently `{"groundedness"}`).
- Each label entry is `{"metric_name", "engine_kinds", "validation_status": "not_validated", "reason_code": "no_validation_record"}`.
- `release/service.py` adds the list to the decision details under `unvalidated_judge_metrics`.
- `api/models.py` gives `DecisionResponse` a field `unvalidated_judge_metrics`, with default `[]`. `api/evaluations.py::_decision_response` copies it from the details.
- A decision persisted before this change has no such key and reports `[]`.

What did not change: no outcome, rule, rule catalog entry, policy hash, ruleset or pinned hash, for either 2.0.0 or 3.0.0. The label is display and audit only. No engine reads it. The outbox event payload does not include decision details, so it is unchanged.

Fail-closed choice made without asking: a groundedness result whose evaluator has no manifest (engine kind `undeclared`, for example the release fixture judge) is still labelled. The policy treats the metric as an LLM-judge metric whatever its manifest says.

### INSPECTED ONLY: plans and strategies that make groundedness release-critical or thresholded

No plan was changed.

| File:line | What |
|---|---|
| `src/ai_eval_platform/planning/strategies.py:162-202` | `AGENTIC_RAG_CHANGE_REQUIREMENTS` includes the groundedness requirement for change types chunking (172), prompt (186), model (191), code (197) and context (201). |
| `src/ai_eval_platform/planning/strategies.py:215` | The groundedness requirement needs capability `grounding`. |
| `src/ai_eval_platform/planning/strategies.py:243` | The groundedness requirement declares metrics `("groundedness", "citation")`. |
| `src/ai_eval_platform/planning/strategies.py:351-356` | `baseline_requirements` includes groundedness. |
| `src/ai_eval_platform/planning/domain.py:233` | `required_for_release: bool = True` is the default, so these requirements are release-critical through `src/ai_eval_platform/release/matrix.py:419`. |
| `src/ai_eval_platform/planning/strategies.py:519` onward | `MultiStepToolAgentStrategy` declares no groundedness requirement. |
| `.env.example:123` | The example threshold covers `exact_match` only. No shipped default thresholds groundedness. `DEFAULT_RULES` comes from the environment. |
| `.env.example:124`, `.env.example:129` | The example statistical gate lists groundedness as `statistically_ungated`. |
| `src/ai_eval_platform/orchestration/change_trigger.py:136-140` | A docstring example uses `metric_thresholds={"groundedness": 0.7}`. Documentation only; it is not wired. |

## D2. A plan that declares `claim_support` under 2.0.0 or 3.0.0 is refused before any agent call

- `evaluation/metric_semantics.py` gains `CASE_OUTCOME_EVIDENCE_METRICS = frozenset({"claim_support"})`. This file is on the guard test's allowlist, so the runtime layers never contain the literal.
- New `release/plan_admission.py::case_outcome_metric_refusal(plan, rules)`. It returns a refusal message when the plan's requirements declare such a metric and `decision_semantics_version_for(rules)` is not 4.0.0. Otherwise it returns `None`.
- The refusal is called at two points:
  - `release/service.py::_pin_policy_version`, which raises `ReleaseExecutionError` before the executor runs;
  - `orchestration/api_trigger.py::ApiTriggerService.begin`, which raises `TriggerNotReady` before a plan, an execution or a pending job is persisted.
- The worker path `ApiTriggerService.execute` has no separate check, because a job carrying the metric can no longer be created.
- No strategy declares `claim_support`, so existing plans and pinned decisions are unchanged. The tests assert this.
- The C1 error-row xfails are unchanged: the 17 strict xfails in `tests/policy/test_unvalidated_judge_cannot_loosen.py` and the 4 in `tests/evaluation/test_claim_support_injection.py`.

## D3. U+0085 (NEL) is deferred to a future judge implementation version

`docs/evaluation/claim_support_judge.md` gains a known-limitation bullet after "Injection safety". It states:

- what is not escaped;
- the effect;
- the evidence: the 4 strict xfails and item `inj-11`;
- the decision: the fix waits for a future implementation version, and frozen v3 is unchanged.

No code changed for D3.

## Files

Modified (snapshotted):
- `src/ai_eval_platform/release/service.py` (LF)
- `src/ai_eval_platform/orchestration/api_trigger.py` (CRLF kept)
- `src/ai_eval_platform/evaluation/metric_semantics.py` (CRLF kept)
- `src/ai_eval_platform/api/models.py`
- `src/ai_eval_platform/api/evaluations.py`
- `docs/evaluation/claim_support_judge.md`

New:
- `src/ai_eval_platform/release/plan_admission.py`
- `src/ai_eval_platform/release/judge_labels.py`
- `tests/release/test_unvalidated_judge_labels.py` (5 tests)
- `tests/release/test_case_outcome_metric_admission.py` (9 tests)
- this report

No expected reference value changed. No test was weakened, deleted or skipped. No code comments were added.

## Verification

| Scenario | Label | Evidence |
|---|---|---|
| 14 new Part D tests | TESTED AND PASSED | 14 passed in 29 s |
| Focused suites: `tests/evaluation/test_claim_support_judge.py`, `tests/release`, `tests/api`, `tests/orchestration`, `tests/worker`, `tests/policy`, `tests/deployment` | TESTED AND PASSED | 1213 passed, 4 skipped, 17 xfailed in 812.90 s |
| Full suite `env -u DATABASE_URL python -m pytest -q --tb=short -rs` | TESTED AND PASSED | 5827 passed, 106 skipped, 21 xfailed, 0 failed in 875.59 s. The slice 3a test files, written while this run was going, were excluded with `--ignore` for this run only. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 287 modules found, 287 imported, `RESULT: OK` |
| 2.0.0 and 3.0.0 outcomes, rules and policy hash unchanged with the label present | TESTED AND PASSED | `test_unvalidated_judge_labels.py` asserts ALLOWED, `all_requirements_satisfied` and hash `30e70e3d…` |
| Ruff F401/F821/F841 on the changed files | TESTED AND PASSED with one pre-existing finding | `api_trigger.py:67`: unused `Agent` import, already present in the snapshot and not touched |
| PostgreSQL behaviour of the label and the refusal | NOT TESTED | `DATABASE_URL` not set; 106 PostgreSQL/Kafka tests skipped |
