# Final Engineering Audit & Remediation — Routing, Planning, and Dataset Selection

## 1. Executive Summary

Overall result: The routing and planning packages are well-structured, deterministic, and well-tested. The highest-priority gap identified by this audit was that routing produced a DatasetSelection that the planning layer silently discarded, leaving two independent dataset selectors with no reconciled contract. This has been resolved by adopting an explicit candidate-set contract: routing restricts planning to a permitted set of dataset versions, and planning's DatasetMatcher remains the sole final selector within that set.

Fixes implemented:
- DatasetMatcher.match() now accepts an optional allowed_dataset_version_ids restriction.
- PlanRequest now carries allowed_dataset_version_ids (normalized to a tuple).
- EvaluationPlanner.plan() forwards the restriction to the matcher.
- EvaluationPlanningOrchestrator.plan() now captures the RoutingResult, derives the allowed set from DatasetSelection (dataset ids + version), detects unsatisfiable constraints, records them as limitations, and passes the restriction into the plan request.
- Added 7 focused tests in tests/planning/test_routing_dataset_contract.py.

Critical unresolved issues: None blocking. Historical evaluation-result support remains unimplemented (documented). No built-in routing strategies exist (by design).

Readiness: Ready for further development of the routing/planning integration under the candidate-set contract, with the limitations documented in section 10.

## 2. Repository and Git Baseline

- Branch: upload-project
- HEAD at audit start: 151f7b5bf9f4107a0c0783d043891f416550c95b
- Initial working tree: modified THE_RRREPORT.md, modified src/ai_eval_platform/planning/__init__.py; untracked src/ai_eval_platform/planning/integration.py, tests/planning/test_integration.py, meaning.md, plus scratch artifacts.
- Pre-existing modifications were preserved; no commit, push, reset, or clean was performed.
- Files attributable to this task: src/ai_eval_platform/planning/dataset_matcher.py, src/ai_eval_platform/planning/planner.py, src/ai_eval_platform/planning/integration.py, tests/planning/test_routing_dataset_contract.py, and MMMD.md.
EOF
## 3. Before: Original Architecture

Component responsibilities:
- Routing (routing/): validates an AgentDescriptor, resolves an AgentRoutingStrategy by agent type, derives an AgentProfile, and selects a DatasetSelection (dataset ids + version + rationale + limitations). No built-in strategies are shipped; callers register them.
- Planning (planning/): ChangeAnalyzer compares two agent versions; AgentTypeStrategy (only AgenticRAGStrategy shipped) turns changes + capabilities into EvaluationRequirements; DatasetMatcher matches requirements to DatasetDescriptors by declared coverage; EvaluationPlanner merges, dedups, matches, and builds an EvaluationPlan.
- Integration (planning/integration.py): RoutingToPlanningAdapter converts routing's AgentDescriptor (dataclass) to planning's AgentDescriptor (pydantic), dropping protocol. PriorEvidenceProvider reads PersistedEvidenceRecord rows (only signal/rca_finding) into RiskEvidence. EvaluationPlanningOrchestrator runs routing (validation side-effect), adapts, fetches evidence, builds a PlanRequest, and plans.

Data flow (before): RoutingAgentDescriptor -> AgentRoutingDispatcher.dispatch (result discarded) -> RoutingToPlanningAdapter.adapt -> PlanRequest (no routing selection) -> EvaluationPlanner -> DatasetMatcher -> EvaluationPlan. Routing's DatasetSelection was never consumed by planning.

Models:
- Two distinct AgentDescriptor types: routing's frozen dataclass (carries protocol) and planning's frozen pydantic model (no protocol). Conversion is lossless except protocol (intentionally dropped).
- DatasetSelection: dataset_ids tuple, dataset_version str, strategy_name, rationale, limitations. Represents a routing-level dataset/version choice with reviewable rationale.
- DatasetDescriptor: declares capabilities_covered, requirement_types_covered, agent_types_supported, quality, cost, recency, active flag.

Evidence:
- PriorEvidenceProvider.fetch_for_agent reads records scoped to subject_type=agent, subject_id=agent_id, domain evaluation, filters to signal/rca_finding, excludes records scoped to a different agent, skips unvalidatable records, sorts by evidence_id.
- Historical evaluation results (EvaluationResult) are NOT consumed; only signals and RCA findings are.

Extension:
- Both routing and planning use explicit registries with duplicate/unsupported-type errors. Only AgenticRAGStrategy is shipped for planning; no routing strategies are shipped.

## 4. Findings and Evidence

Findings:
- F1 (High): Routing DatasetSelection is silently discarded by the orchestrator; two independent selectors can disagree. Evidence: integration.py EvaluationPlanningOrchestrator.plan called self._dispatcher.dispatch(...) without using the return value; PlanRequest had no routing-selection field. Resolution: candidate-set contract implemented.
- F2 (Medium): No explicit contract documented between routing selection and planning matches. Evidence: routing/models.py DatasetSelection; planner.py DatasetMatcher usage. Resolution: documented and implemented.
- F3 (Low): DatasetMatcher had no way to restrict candidate set. Evidence: dataset_matcher.py match() signature. Resolution: added allowed_dataset_version_ids.
- F4 (Info): Historical evaluation results not consumed. Evidence: storage/models.py EvaluationResult; integration.py _OBSERVED_RISK_SOURCES. Resolution: documented; no change (out of scope).
- F5 (Info): No built-in routing strategies. Evidence: routing/ contains no strategy implementations. Resolution: accepted design (callers register).

## 5. After: Final Architecture

Data flow (after): RoutingAgentDescriptor -> AgentRoutingDispatcher.dispatch -> RoutingResult (selection used) -> RoutingToPlanningAdapter.adapt -> (allowed ids derived) -> PlanRequest(allowed_dataset_version_ids=...) -> EvaluationPlanner -> DatasetMatcher (restricted) -> EvaluationPlan. Routing's limitations and rationale surface on the plan.

Candidate-set contract:
- Routing's DatasetSelection.dataset_ids + dataset_version define the permitted dataset versions.
- Planning's DatasetMatcher is the sole final selector, choosing within (and only within) that set.
- If no permitted dataset can cover a requirement, it becomes a CoverageGap and the plan is blocked.
- If the routing selection matches no provided dataset, an explicit limitation is added.
- Direct planner usage (no routing) leaves the set empty, meaning no restriction (optional).

Generic core preserved: DatasetMatcher and EvaluationPlanner operate on generic ids, not routing types. No agent-type-specific logic added.
EOF
## 6. Routing <-> Planning Dataset Contract

- DatasetSelection means: a routing-level dataset/version choice with rationale and limitations, produced by an agent-type routing strategy.
- It is a candidate restriction (not a hard single-dataset mandate, not a pure preference, not independent): planning may choose any permitted dataset that covers the requirement; routing does not make the final per-requirement decision.
- Planning consumes it via allowed_dataset_version_ids on PlanRequest.
- DatasetMatcher selects the final dataset by declared coverage + quality/cost/recency scoring, tie-broken by dataset_version_id.
- On disagreement or insufficient coverage: coverage gap + blocked status + explicit limitation. No silent ignore.
- Rationale is inspectable via DatasetMatch.rationale and plan limitations/metadata.

Test scenarios (all passing):
1. Routing and planning agree on a valid dataset - test_routing_and_planning_agree_on_valid_dataset.
2. Routing recommends a dataset that fails final coverage - test_routing_recommended_dataset_fails_coverage.
3. Multiple candidate datasets with different coverage - test_multiple_candidates_different_coverage.
4. No eligible dataset exists - test_no_eligible_dataset_exists.
5. Routing output absent/optional - test_routing_output_absent_optional_direct_planner.
6. Deterministic selection under tied scores - test_deterministic_selection_tied_scores.
7. Routing constraint conflicts with strategy requirements - test_routing_constraint_conflicts_with_strategy_requirements.

## 7. Before-and-After Comparison

Area | Before | After
- Routing to Planning: Selection discarded -> Selection restricts candidates
- DatasetMatcher: No candidate restriction -> allowed_dataset_version_ids param
- PlanRequest: No allowed field -> allowed_dataset_version_ids
- Determinism: Already deterministic -> Unchanged
- Evidence: Signals/RCA only -> Unchanged
- Extensibility: Registry-based -> Unchanged

## 8. Exact File Change Inventory

Source:
- src/ai_eval_platform/planning/dataset_matcher.py (modified): added allowed_dataset_version_ids to match() and _eligible().
- src/ai_eval_platform/planning/planner.py (modified): added allowed_dataset_version_ids to PlanRequest, normalized to tuple, forwarded to matcher, recorded in metadata.
- src/ai_eval_platform/planning/integration.py (modified): capture RoutingResult, derive allowed ids, detect unsatisfiable constraint, extend limitations, pass restriction.

Tests:
- tests/planning/test_routing_dataset_contract.py (created): 7 tests for the candidate-set contract.

Documentation:
- MMMD.md (created): this report.

Pre-existing (not attributed to this task):
- src/ai_eval_platform/planning/__init__.py, THE_RRREPORT.md, meaning.md, planning/integration.py (original), tests/planning/test_integration.py were pre-existing/untracked before this audit.

## 9. Verification Results

- python -m pytest tests/planning tests/routing -q -> 180 passed.
- python -m pytest tests/planning/test_routing_dataset_contract.py -q -> 7 passed.
- python -m pytest tests -q -> 1015 passed, 21 skipped, 1 warning.
- Runtime behavior verified via tests (candidate restriction, gaps, blocked status, determinism).

## 10. Remaining Limitations and Risks

- No built-in routing strategies (by design; callers register).
- Only one planning strategy (AgenticRAGStrategy) shipped.
- Historical evaluation results (EvaluationResult) are not consumed by planning; only signals and RCA findings are. Implementing support requires a clean contract extension (out of scope here).
- Evidence freshness/scope: PriorEvidenceProvider filters by agent and domain but does not apply staleness windows by default (repository supports observed_after/observed_before but provider does not expose them).
- Dataset restriction is by version id string matching; mismatches between routing's id space and planning's dataset_version_id space yield an empty permitted set (surfaced explicitly).

## 11. Next Steps

1. Expose staleness windows in PriorEvidenceProvider.
2. Define a contract for consuming historical EvaluationResult records.
3. Add a second agent-type strategy to validate extensibility end-to-end (test-only already possible).

## 12. Final Engineering Verdict

- Correct: adapter boundary, deterministic planning, coverage-gap reporting, evidence scoping.
- Improved: routing selection now meaningfully constrains planning; no silent contradictions.
- Uncertain: id-space alignment between routing and planning datasets (handled explicitly but not normalized).
- Must fix before relying: none critical.
- Can defer: historical evaluation-result support, staleness windows, additional strategies.
EOF
