# R10 Phase 2c Slice 3: StatisticalGateRules, hash-preserving serializer, environment variable

Date: 2026-12-22. Plan: `docs/reports/R10_phase2c_plan.md` §5 and §0c (decisions 1, 2, 3, 5, 8; amendment A4). Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. No Git, no installs.

**Result: TESTED AND PASSED.** The pinned hashes are unchanged.

## What was built

New module `src/ai_eval_platform/policy/statistical_gate.py`:

- **`StatisticalGateRules`**: frozen, `extra="forbid"`.

  | Field | Default and validation |
  |---|---|
  | `gating_metrics` | Required, non-empty. Each metric must be registered, `is_score`, of scale `binary` or `bounded_continuous`, and `higher_is_better`. |
  | `margins` | Required. Its keys must equal `gating_metrics`: a missing margin is a validation error (decision 5), and so is a margin for an ungated metric. Each margin is finite with 0 < δ < upper − lower. |
  | `alpha` | Required (no default), 0 < α < 0.5. |
  | `min_effective_pairs` | 15, ≥ 10 |
  | `min_pairs_continuous_noninferiority` | 100, ≥ 100 (A4) |
  | `max_unpaired_fraction` | 0.0, in [0, 1) |
  | `permutation_resamples` | 20000, ≥ 2000 |
  | `exact_enumeration_max_pairs` | 16, in 1–20 |
  | `seed` | 0, ≥ 0 |
  | `method_version` | `Literal["paired-gate/2"]` |

  `gating_metrics` serialises sorted and `margins` serialises with sorted keys, so the dump is canonical.
- **`parse_statistical_gate(raw)`**: strict JSON for `AI_EVAL_POLICY_STATISTICAL_GATE`. An empty or blank value gives `None`. Errors name the variable and pydantic field locations and types, and never the input value (`include_input=False`).
- `GATE_METHOD_VERSION`, `GATEABLE_SCALES` and `UNGATED_DEFAULT_POLICY_VERSIONS = {"1.7.0", "1.7.1"}`.

`src/ai_eval_platform/policy/engine.py` (LF preserved):

- `PolicyRules.statistical_gate: StatisticalGateRules | None = None`.
- A wrap `model_serializer` drops the `statistical_gate` key when it is `None`, in both python and json mode. An ungated dump, and therefore `rules_content_hash`, is byte-identical to before.
- A ruleset with a gate must not use the ungated default versions 1.7.0 or 1.7.1.
- `rules_from_environment`:
  - with `AI_EVAL_POLICY_STATISTICAL_GATE` set, it builds a gated ruleset (composable with thresholds) and **requires** `AI_EVAL_POLICY_VERSION`;
  - with neither thresholds nor a gate set, behaviour is unchanged (returns `PolicyRules()`; a version on its own is still refused).

Nothing enables the gate by default. With the variable unset, `DEFAULT_RULES` (`engine.py`, computed at import by `rules_from_environment()`) equals `PolicyRules()`.

## Choices made without the owner (fail-closed)

1. **Explicit version required.** A gated environment ruleset has no default version and must name `AI_EVAL_POLICY_VERSION` explicitly. A default would let two different gate configurations share a version.
2. **Ungated metric margins refused.** A margin for a metric that is not gated is refused rather than ignored.
3. **No coercion of `alpha` or margins.** Pydantic's float parsing accepts JSON numbers. Strings like `"secret-token-123"` are refused without echoing them.
4. **Numerical dependencies.** `policy.statistical_gate` does not import `statistics.paired_gate`; the method version literal is duplicated (`"paired-gate/2"`), so the engine import stays free of numpy and scipy. A test asserts that the two are equal.

## Tests

`tests/policy/test_statistical_gate_rules.py` has 40 collected tests:

- pinned hashes for `PolicyRules()` and the thresholded ruleset;
- no `statistical_gate` key in an ungated dump, and a round-trip with an identical hash;
- a gated dump that is canonical, round-trips and hashes differently, with a different margin giving a different hash;
- defaults matching the owner decisions;
- a missing or extra margin;
- 19 invalid-configuration cases, and no default for alpha;
- the signed range for semantic_similarity;
- refusal of the ungated default versions;
- environment behaviour: unchanged without the gate, gated with a version, composed with thresholds, explicit version required;
- no value leaks for 4 malformed inputs, and an empty value gives `None`.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Failing first | TESTED AND FAILED (intended) | Collection error: `ai_eval_platform.policy.statistical_gate` did not exist (`p2c_s3_failing.log`). |
| New tests, `test_rule_catalog.py` and `test_metric_threshold_config.py` | TESTED AND PASSED | `81 passed in 16.84s` |
| `tests/policy`, `tests/release`, `tests/deployment` | TESTED AND PASSED | `372 passed in 309.55s` (`p2c_s3_focused.log`) |
| ruff F401/F821 on the changed files | TESTED AND PASSED | `All checks passed!` |
| Full suite | NOT TESTED in this slice | Per the owner, the full suite runs after slices 4 and 6 only. |

No existing assertion changed.

## Snapshot

`/mnt/c/Users/user/R10_2c_snapshots/slice3/src/ai_eval_platform/policy/engine.py`. New files:
- `policy/statistical_gate.py`;
- the test file;
- this report.
