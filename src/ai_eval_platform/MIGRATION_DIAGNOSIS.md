# Planning Migration Diagnosis Report

## 1. Executive Summary

The Planning package should remain at its tracked, intended location
`src/ai_eval_platform/planning/`. The copy under
`src/ai_eval_platform/routing/planning/` is a misplaced duplicate whose
relative imports only resolve when the file lives in the top-level Planning
package. The useful work (candidate-set contract + integration layer) must be
ported into the top-level package; the misplaced copy must then be removed.

No Git state was changed to produce this report.

## 2. Evidence-Based Comparison Table

| File (HEAD planning/) | Alt (routing/planning/) | Lines HEAD -> alt | Meaningful changes | Correctness |
|---|---|---|---|---|
| `__init__.py` | `__init__.py` | 103 -> 114 | Adds exports for `EvaluationPlanningOrchestrator`, `PriorEvidenceProvider`, `RoutingToPlanningAdapter`; fixes em-dash encoding | Correct in intent; misplaced location breaks imports |
| `change_analysis.py` | `change_analysis.py` | 720 -> 720 | None (byte-identical aside from none) | Identical; no migration issue |
| `dataset_matcher.py` | `dataset_matcher.py` | 281 -> 293 | Adds `allowed_dataset_version_ids` param; filters eligible datasets to routing-permitted set | Correct contract; lives in wrong package |
| `domain.py` | `domain.py` | 454 -> 454 | Em-dash encoding fix only | Cosmetic; no behavior change |
| `planner.py` | `planner.py` | 753 -> 761 | Adds `PlanRequest.allowed_dataset_version_ids` field + normalization; passes it to matcher; records it in plan metadata | Correct contract; lives in wrong package |
| `strategies.py` | `strategies.py` | 421 -> 421 | None | Identical |
| (absent in HEAD) | `integration.py` | n/a -> 265 | New: adapter, prior-evidence provider, orchestrator; derives allowed ids; unsatisfiable-constraint detection | Logic correct only if file is at `planning/integration.py`; broken at current path |

Notes:
- `integration.py` relative imports (`from ..routing`, `from ..storage.*`, `from .domain`, `from .planner`) resolve correctly ONLY when the module is `ai_eval_platform.planning.integration`. At `ai_eval_platform.routing.planning.integration`, `..routing` becomes `ai_eval_platform.routing.routing` (nonexistent) and `..storage` becomes `ai_eval_platform.routing.storage` (nonexistent).
- The only behavioral additions are the candidate-set contract and the integration layer; everything else is cosmetic encoding.

## 3. Exact Root Cause

1. The tracked top-level package `src/ai_eval_platform/planning/` was deleted from the working tree (all 6 files show as `D`).
2. No replacement exists at the same path, so `import ai_eval_platform.planning` raises `ModuleNotFoundError: No module named 'ai_eval_platform.planning'`.
3. `tests/planning/conftest.py` (line 10) imports `ai_eval_platform.planning.domain`, so collection fails before any test runs:
   `ImportError while loading conftest ... ModuleNotFoundError: No module named 'ai_eval_platform.planning'`.
4. An untracked duplicate exists at `src/ai_eval_platform/routing/planning/` but is itself non-importable because its `integration.py` uses relative imports written for the top-level package location.
5. No application code imports `routing.planning`; repository-wide search returned zero hits, confirming the duplicate is not wired anywhere.
6. Therefore the failure is not a missing dependency or test error; it is a misplaced/deleted package with no compatibility shim.

Executed verification:
- `python -c "import ai_eval_platform.planning"` -> ModuleNotFoundError (exit 1).
- `python -c "import ai_eval_platform.routing.planning"` -> ModuleNotFoundError: No module named 'ai_eval_platform.routing.routing' (exit 1).
- `pytest tests/planning/test_routing_dataset_contract.py` -> conftest ImportError (exit 1).
EOF
## 4. Migration Decision and Rationale

Recommended strategy: **restore the original top-level Planning package, then selectively port the proven changes; remove the misplaced duplicate.**

Rationale (evidence):
- Intended package path is top-level `ai_eval_platform.planning`:
  - pyproject sets `package-dir = {"" = "src"}` and discovers `ai_eval_platform*`; both paths are discoverable, but discoverability alone does not imply intent.
  - Every test and conftest references `ai_eval_platform.planning.*` (12 files). None references `routing.planning`.
  - `integration.py`'s relative imports (`..routing`, `..storage`) only resolve at the top-level location. This is decisive evidence that the file was authored for `planning/integration.py`, not for `routing/planning/integration.py`.
  - The routing package's `__init__.py` does not export planning types, so there is no second public API surface.
- The duplicate contains real, valuable work (candidate-set contract + integration layer) that must be preserved, but it is not runnable in its current location.
- Restoring from HEAD re-establishes the tested baseline; porting the small contract changes and adding `integration.py` is the minimal, reviewable delta.
- A full migration to `routing/planning/` would require rewriting all relative imports to `..`/`...` and updating 12+ test/conftest/docstring references for no benefit; it would be a larger, riskier change and is not justified by the repository.

Rejected alternatives:
- "Complete deliberate migration to routing/planning": would require changing `..routing`/`..storage` to `..`/`...storage` and updating all callers/tests; not minimal; no evidence of intent.
- "Keep both copies": leaves a broken, non-importable duplicate and duplicate public APIs; confusing for review.

## 5. Exact Files That Would Need Modification (future, after approval)

Restore (from HEAD, re-creates tracked baseline):
- `src/ai_eval_platform/planning/__init__.py`
- `src/ai_eval_platform/planning/change_analysis.py`
- `src/ai_eval_platform/planning/dataset_matcher.py`
- `src/ai_eval_platform/planning/domain.py`
- `src/ai_eval_platform/planning/planner.py`
- `src/ai_eval_platform/planning/strategies.py`

Port into top-level package (from routing/planning copy, with import paths unchanged because they are already correct there):
- `src/ai_eval_platform/planning/__init__.py`: add integration exports + docstring line (as in diff).
- `src/ai_eval_platform/planning/dataset_matcher.py`: add `allowed_dataset_version_ids` param + filtering.
- `src/ai_eval_platform/planning/planner.py`: add `PlanRequest.allowed_dataset_version_ids` field + metadata + pass-through.
- `src/ai_eval_platform/planning/integration.py`: add new file (imports already correct for this location).
- `src/ai_eval_platform/planning/domain.py`: optional encoding fix only.

Remove after port (avoid duplicate):
- `src/ai_eval_platform/routing/planning/` (entire directory).

No changes needed to:
- `pyproject.toml` (package discovery already covers `ai_eval_platform*`).
- `tests/planning/*` (imports already target top-level path).
- `src/ai_eval_platform/routing/*` (unchanged).

## 6. Risks and Compatibility Concerns

- Porting must preserve the exact candidate-set semantics; any divergence breaks the 7 contract tests.
- `ChangeDescription` must support `limitations` and `model_copy` (used by orchestrator); verify during repair.
- `EvalutionPlanningOrchestrator.plan` mutates `changes` via `model_copy`; if `ChangeDescription` is not a pydantic model this will fail.
- Duplicate removal must happen only after port verification to avoid losing work.
- Em-dash encoding fixes are cosmetic; low risk but should be reviewed in diff.
- Remote name mismatch: configured origin is `ai_evaluation_platform`, task expected `ai_agent_evaluation`. Confirm intended target before any push.
- Repository privacy cannot be verified from CLI; confirm in GitHub settings.
EOF
## 7. Test Commands and Expected Coverage

Executed (already run, results recorded):
- `pytest tests/routing` -> 52 passed, 0 failed (exit 0).
- `pytest tests/planning/test_routing_dataset_contract.py` -> FAILED at collection: ModuleNotFoundError (exit 1).
- `pytest tests/planning/test_integration.py` -> FAILED at collection: ModuleNotFoundError (exit 1).
- `python -c "import ai_eval_platform.planning"` -> ModuleNotFoundError (exit 1).
- `python -c "import ai_eval_platform.routing.planning"` -> ModuleNotFoundError (routing.routing) (exit 1).

Expected after repair (NOT yet executed; predictions only):
- `python -c "import ai_eval_platform.planning; import ai_eval_platform.routing.planning"` -> second should fail (duplicate removed); first succeeds.
- `pytest tests/planning/test_routing_dataset_contract.py` -> 7 passed (contract tests).
- `pytest tests/planning/test_integration.py` -> all integration tests passed (count TBD from file).
- `pytest tests/planning` -> full planning suite passed (baseline 8 modules + 2 new = 10 modules).
- `pytest tests/routing tests/planning` -> routing 52 + planning all passed.
- Full suite -> expected to return to prior 1015 passed / 21 skipped range (must be re-measured; do not assume).

Smallest verification sequence:
1. Import smoke: `python -c "from ai_eval_platform.planning import EvaluationPlanningOrchestrator, RoutingToPlanningAdapter, PriorEvidenceProvider"`.
2. Contract suite: `pytest tests/planning/test_routing_dataset_contract.py -q`.
3. Integration suite: `pytest tests/planning/test_integration.py -q`.
4. Planning full: `pytest tests/planning -q`.
5. Combined: `pytest tests/routing tests/planning -q`.

## 8. Ordered Remediation Plan (proposal only; await approval)

1. Confirm intended target repository and privacy with user (remote mismatch).
2. Restore top-level Planning package from HEAD (re-creates 6 tracked files). [git restore --source=HEAD -- src/ai_eval_platform/planning/]
3. Port candidate-set changes + integration layer into top-level package using the routing/planning copy as source (manual, reviewed diff; no git operations).
4. Run import smoke + contract + integration + planning + combined suites; record exit codes and counts.
5. Remove `src/ai_eval_platform/routing/planning/` duplicate only after suites pass.
6. Run full suite; compare to prior 1015/21 baseline.
7. Stage only approved files on a new review branch; do not commit/push until explicit approval.

STOP: no implementation or Git changes have been made. Awaiting explicit approval.
