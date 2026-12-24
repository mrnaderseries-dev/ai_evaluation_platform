content = r'''# Final Engineering Audit & Remediation — Routing, Planning, and Dataset Selection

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
'''
open('MMMD.md', 'w', encoding='utf-8').write(content)
print('part1 done')
'''