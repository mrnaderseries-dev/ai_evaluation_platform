# Investigation Report: Routing + Planning GitHub Review Preparation

## A. Repository State

- Current directory: `C:\Users\user\ai-evaluation-platform`
- Branch: `upload-project`
- Upstream: `origin/upload-project` (ahead 0, behind 0)
- Remote (actual): `origin https://github.com/mrnaderseries-dev/ai_evaluation_platform.git`
- Remote (task-expected): `mrnaderseries-dev/ai_agent_evaluation` — MISMATCH with actual remote.
- HEAD: `151f7b5 (HEAD -> upload-project, origin/upload-project)`
- Last 5 commits:
  - 151f7b5 Fix routing package, export planning types, add test coverage
  - 81bf9f7 Declare httpx2 test dependency for Starlette TestClient
  - 1449fc1 Add initial CI workflow
  - a921e82 Ignore local-only scratch artifacts
  - 8074b2b Add RCA report layer with scope-checked analysis, persistence, and retrieval API

Working tree status (short):
- Modified (tracked): `THE_RRREPORT.md`, `src/ai_eval_platform/planning/*` (all deleted), `src/ai_eval_platform/planning/__init__.py` (deleted)
- Actually: all 6 tracked planning files are deleted (`D`).
- Untracked: `src/ai_eval_platform/routing/planning/*` (7 files), `tests/planning/test_integration.py`, `tests/planning/test_routing_dataset_contract.py`, plus many scratch/report/artifact files and suspicious top-level dirs.

Secrets scan: only `.env.example` found; no `.env`, keys, or credential files. `.env.example` is a template (likely tracked). No secrets detected in untracked artifacts by filename.

Generated/suspicious artifacts present at repo root: `ai_agent_evaluation/`, `ai_evaluation_platform/`, `bject -First 180`, `statistical_analysis_layer.md`, `tatistical analysis layers\uf022`, `True`, `_buffer.txt`, plus numerous `*.md` reports and `scratchpad/`. These must be excluded from any review scope.

Privacy: cannot verify repository visibility from the CLI; remote URL alone does not prove privacy. Recommend confirming via GitHub settings before pushing (do not change visibility).

## B. Routing + Planning File Map

### Routing package: `src/ai_eval_platform/routing/`
- `__init__.py` — exports routing public API.
- `models.py` — `AgentDescriptor` (frozen dataclass: agent_id, agent_type, protocol, capabilities, agent_version, metadata), `DatasetSelection`, `AgentProfile`, etc.
- `protocols.py` — `AgentRoutingStrategy` protocol.
- `registry.py` — `AgentRoutingRegistry` (duplicate/unsupported type validation).
- `dispatcher.py` — `AgentRoutingDispatcher.dispatch()` validates descriptor, resolves strategy by agent type, derives profile, returns routing result including `DatasetSelection`.

### Planning package (tracked at HEAD): `src/ai_eval_platform/planning/`
- `__init__.py` — exports planning public API.
- `change_analysis.py` — `ChangeAnalyzer`, `AgentVersionSnapshot`, `ChangeDescription`, `ComponentChange`.
- `domain.py` — `AgentDescriptor` (pydantic), `DatasetDescriptor`, `DatasetMatch`, `EvaluationPlan`, `EvaluationRequirement`, `CoverageGap`, `RiskEvidence`, `PlanStatus`, helpers.
- `strategies.py` — `AgenticRAGStrategy`, `AgentTypeStrategy`, `StrategyRegistry`.
- `dataset_matcher.py` — `DatasetMatcher.match()` (coverage + quality/cost/recency scoring, deterministic tie-break by dataset_version_id).
- `planner.py` — `EvaluationPlanner`, `PlanRequest` (frozen-ish dataclass with normalized tuples), `explain_plan`, `validate_plan`.
- `integration.py` (untracked at HEAD, added during prior work) — `RoutingToPlanningAdapter`, `PriorEvidenceProvider`, `EvaluationPlanningOrchestrator`.

### Alternative (untracked): `src/ai_eval_platform/routing/planning/`
- Same 7 files as above, but nested under routing. Imports are broken (see Migration Assessment). Contains the candidate-set contract changes (allowed_dataset_version_ids) in `dataset_matcher.py`, `planner.py`, `integration.py`.

### Tests
- `tests/routing/*` — 52 tests, all passing.
- `tests/planning/conftest.py` (tracked) + 8 tracked test modules.
- `tests/planning/test_integration.py` (untracked) — integration tests.
- `tests/planning/test_routing_dataset_contract.py` (untracked) — 7 contract tests.

### Contracts
- Change Analysis: diffs two agent versions -> `ChangeDescription` (model/prompt/tools/retrieval/config where supported).
- Routing: `AgentRoutingDispatcher` validates + selects strategy -> `DatasetSelection` (dataset_ids, dataset_version, rationale, limitations).
- Dataset Selection: routing permits a set; matcher selects final within set; no silent out-of-set selection.
- Planning: `EvaluationPlanner.plan(PlanRequest)` -> `EvaluationPlan` (requirements, matches, gaps, status).
- Integration: adapter (routing descriptor -> planning descriptor, drops protocol), evidence provider (signal/rca_finding only), orchestrator end-to-end.
- Tests verify public contracts; routing constraints preserved through planning (contract tests).
EOF
## C. Migration Assessment

Observation: all 6 tracked files under `src/ai_eval_platform/planning/` are deleted in the working tree, while an untracked copy exists under `src/ai_eval_platform/routing/planning/`. This is an incomplete package relocation, not a finished migration:

1. Import breakage in the new package:
   - `routing/planning/integration.py` line 23: `from ..routing import ...` resolves to `ai_eval_platform.routing.routing` (does not exist). Correct would be `from .. import ...`.
   - `routing/planning/integration.py` line 28: `from ..storage.models` resolves to `ai_eval_platform.routing.storage` (does not exist). Correct would be `...storage` or absolute.
   - Result: `import ai_eval_platform.routing.planning` fails; the package is non-importable.
2. No caller references the new path: repository-wide search for `routing.planning` returned zero hits. Tests, conftest, and `__init__.py` docstrings still reference `ai_eval_platform.planning`.
3. Tests are broken: `tests/planning/conftest.py` imports `ai_eval_platform.planning.*`, which no longer resolves. `pytest tests/planning/...` fails at collection with ModuleNotFoundError.
4. The new copy contains the candidate-set contract changes (allowed_dataset_version_ids) developed during the prior task; the tracked original (HEAD) does not. So the contract work exists only in the broken copy.
5. The original tracked package is recoverable from HEAD (`git restore src/ai_eval_platform/planning/`) and was the runnable, tested baseline (1015 passed before this migration state).

Conclusion: this is an unfinished/incomplete refactor (accidental or abandoned migration), not an intentional relocation. The alternative package is NOT complete or runnable. Do NOT assume it is correct.

Recommendation: resolve the migration (fix relative imports, update callers/tests, decide final package location, remove duplicate) before review. Until then, treat `routing/planning/` as an in-progress, non-runnable copy and preserve both copies for comparison.

## D. Test Results

- `pytest tests/routing` -> 52 passed, 0 failed, 0 skipped (exit 0).
- `pytest tests/planning/test_routing_dataset_contract.py` -> FAILED at collection: ModuleNotFoundError `ai_eval_platform.planning` (exit non-zero).
- `pytest tests/planning/test_integration.py` -> same import failure.
- Full suite cannot be validated in current state; prior recorded result (before migration) was 1015 passed / 21 skipped / 1 warning, but that state no longer exists on disk.
- Missing dependencies/services: none new; pytest + httpx2 available. No DB required for these unit tests.
- Not run: planning suite (blocked by broken migration), full suite (blocked).
EOF
## E. Proposed Git Scope

REQUIRED SOURCE (include):
- `src/ai_eval_platform/routing/__init__.py`, `models.py`, `protocols.py`, `registry.py`, `dispatcher.py`
- `src/ai_eval_platform/planning/*` (restore from HEAD first; see plan) — OR `src/ai_eval_platform/routing/planning/*` if reviewer wants the in-progress migration
- `src/ai_eval_platform/storage/*` only if planning tests require it (they do not import storage directly except integration)

REQUIRED TESTS (include):
- `tests/planning/conftest.py`
- `tests/planning/test_integration.py`
- `tests/planning/test_routing_dataset_contract.py`
- `tests/routing/conftest.py` and `tests/routing/test_*.py`

USEFUL REPORT/DOCS (optional, include if reviewer wants context):
- `investgation.md` or `investigation.md` (this audit) — useful but not code.

EXCLUDE:
- `src/ai_eval_platform/scratchpad/`, `scratchpad/` — scratch code and temp outputs.
- `MMMD.md`, `RCA*.md`, `RREPORT.md`, `final_report.md`, `finishing.md`, `meaning.md`, `md.md`, `new_report.md`, `testing.md`, `tests_names.txt`, `gitdiffstat.txt`, `_buffer.txt`, `True`.
- Suspicious top-level dirs/files: `ai_agent_evaluation/`, `ai_evaluation_platform/`, `bject -First 180`, `statistical_analysis_layer.md`, `tatistical analysis layers\uf022`.
- `__pycache__/`, `*.pyc` (generated).
- `.env` (none present; keep `.env.example` only if already tracked).

DO NOT STAGE (until migration resolved):
- The deletions of `src/ai_eval_platform/planning/*` (do not stage `D` entries).
- Do not stage the broken `routing/planning/` copy as the primary implementation unless explicitly approved for inspection.

## F. Risks

- Data loss risk: low if original planning/ restored from HEAD before any commit; high if deletions are staged/discarded.
- Broken imports: `routing/planning/` is non-importable; tests cannot run.
- Duplicated implementations: original (tracked, runnable) vs nested copy (untracked, broken, contains contract changes).
- Secrets: none detected by filename; content-level review still recommended before push.
- Accidental unrelated changes: many untracked scratch/report files would pollute the commit if `git add .` is used (explicitly prohibited).
- Remote mismatch: task expected `ai_agent_evaluation`, actual is `ai_evaluation_platform`; confirm intended target before push.
- Privacy unverified from CLI.

## G. Approval Gate

Proposed commands (DO NOT RUN until approved). These preserve the current branch and create a review branch without committing:

```
git switch -c audit/routing-planning
# Restore the runnable baseline planning package (do NOT discard; this re-creates tracked files):
git restore --source=HEAD -- src/ai_eval_platform/planning/
# Stage only approved source + tests:
git add src/ai_eval_platform/routing/__init__.py src/ai_eval_platform/routing/models.py src/ai_eval_platform/routing/protocols.py src/ai_eval_platform/routing/registry.py src/ai_eval_platform/routing/dispatcher.py
git add src/ai_eval_platform/planning
git add tests/planning/conftest.py tests/planning/test_integration.py tests/planning/test_routing_dataset_contract.py
git add tests/routing
# (Optional) git add investigation.md
# Review staged set:
git status
git diff --cached --stat
```

Do NOT run `git commit` or `git push` until the exact file list and commands are approved. `routing/planning/` is intentionally left unstaged pending migration resolution.
EOF
