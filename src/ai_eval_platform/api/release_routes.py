"""The three write/read routes of the release intake API.

Only these routes exist: register a version, start one evaluation for it, and
read that execution. Everything else in ``api/`` stays read-only.

The trigger answers before the evaluation runs. The execution row is written by
:class:`~ai_eval_platform.orchestration.api_trigger.ApiTriggerService` as a
durable ``pending`` job; the response carries its id and the evaluation is run
by the separate ``ai-eval-platform-evaluation-worker`` process. This module
starts no thread and runs no evaluation itself: nothing here consumes Kafka,
publishes the outbox or starts the change-trigger scheduler.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Generator

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.api.models import (
    AgentVersionRegistration,
    AgentVersionRegistered,
    ExecutionResponse,
    ReliabilityEvidenceResponse,
    TriggerAccepted,
    TriggerRequest,
)
from ai_eval_platform.api.tenant_access import tenant_principal
from ai_eval_platform.security.authorization import Permission
from ai_eval_platform.orchestration.api_trigger import (
    ApiTriggerService,
    TriggerNotReady,
)
from ai_eval_platform.policy.rule_catalog import (
    CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS,
    DECISION_SEMANTICS_VERSION,
    PolicyOutcome,
    PolicyRuleId,
    outcome_for,
)
from ai_eval_platform.planning.artifact_registry import (
    content_fingerprint,
    record_version_artifacts,
)
from ai_eval_platform.planning.requested_metrics import (
    REQUESTED_METRICS_KEY,
    agent_settings,
)
from ai_eval_platform.release.domain import (
    EvidenceReference,
    compute_snapshot_hash,
)
from ai_eval_platform.release.reliability_evidence import (
    ReliabilityEvidenceError,
    ReliabilityEvidenceReport,
    verify_reliability_evidence,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    PolicyDecision,
    new_id,
)
from ai_eval_platform.storage.postgres import get_session, session_scope
from ai_eval_platform.storage.repositories import (
    AgentRepository,
    AgentVersionArtifactRepository,
    AgentVersionRepository,
    PersistedEvidenceBundleRepository,
    PersistedPlanExecutionRepository,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["release-intake"])


def _session() -> Generator[Session, None, None]:
    session = get_session()
    try:
        yield session
    finally:
        session.close()


def _session_factory() -> Callable[[], object]:
    """The transactional factory artifact recording expects."""
    return session_scope


def _trigger_service(request: Request) -> ApiTriggerService:
    service = getattr(request.app.state, "api_trigger", None)

    if service is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "No agent endpoint is configured (AI_EVAL_AGENT_URL is unset); "
                "an evaluation cannot invoke anything."
            ),
        )

    return service


@router.post(
    "/agents/versions",
    status_code=201,
    response_model=AgentVersionRegistered,
)
def register_agent_version(
    body: AgentVersionRegistration,
    request: Request,
    session: Session = Depends(_session),
    session_factory: Callable[[], object] = Depends(_session_factory),
) -> AgentVersionRegistered:
    """Register a version inside the caller's verified tenant scope."""
    principal = tenant_principal(request, session)
    principal.require(Permission.RESOURCE_WRITE)
    agents = AgentRepository(session)
    versions = AgentVersionRepository(session)
    agent = agents.get(
        body.agent_id,
        tenant_id=principal.tenant_id,
        unowned=principal.unowned,
    )

    if agent is None and agents.get(body.agent_id) is not None:
        raise HTTPException(status_code=404, detail="Not found.")

    parent = None

    if body.parent_version_id is not None:
        parent = versions.get(
            body.parent_version_id,
            tenant_id=principal.tenant_id,
            unowned=principal.unowned,
        )

        if parent is None or parent.agent_id != body.agent_id:
            raise HTTPException(status_code=404, detail="Not found.")

    version = versions.get_by_version(
        body.agent_id,
        body.version,
        tenant_id=principal.tenant_id,
        unowned=principal.unowned,
    )

    if version is not None:
        stored_artifacts = AgentVersionArtifactRepository(
            session
        ).fingerprints_for(version.agent_version_id)
        differing = _differing_fields(
            body,
            version=version,
            stored_artifacts=stored_artifacts,
            agent=agent,
        )

        if differing:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Agent version already exists with different content; "
                    "differing fields: "
                    + ", ".join(differing)
                ),
            )

        digests = _artifact_digests(body.artifacts)

        return AgentVersionRegistered(
            agent_id=body.agent_id,
            agent_version_id=str(version.agent_version_id),
            version=body.version,
            artifacts=digests,
        )

    if version is None and versions.get_by_version(
        body.agent_id, body.version
    ) is not None:
        raise HTTPException(status_code=404, detail="Not found.")

    if agent is None:
        agent = agents.create(
            Agent(
                agent_id=body.agent_id,
                name=body.agent_id,
                metadata_json=_metadata(body, {}),
                tenant_id=principal.tenant_id,
            )
        )
    elif body.agent_type is not None or body.capabilities:
        merged = _metadata(body, dict(agent.metadata_json or {}))

        if merged != dict(agent.metadata_json or {}):
            agent.metadata_json = merged

    agent_version_id = new_id()

    try:
        version = versions.create(
            AgentVersion(
                agent_version_id=agent_version_id,
                agent_id=body.agent_id,
                version=body.version,
                code_hash=body.code_hash,
                config=body.stored_config(),
                prompt_version=body.prompt_version,
                model_provider=body.model_provider,
                model_name=body.model_name,
                parent_version_id=body.parent_version_id,
                tenant_id=principal.tenant_id,
            )
        )
        digests = (
            record_version_artifacts(
                session_factory,
                agent_version_id=agent_version_id,
                artifacts=body.artifacts,
                session=session,
            )
            if body.artifacts
            else {}
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    return AgentVersionRegistered(
        agent_id=body.agent_id,
        agent_version_id=agent_version_id,
        version=body.version,
        artifacts=digests,
    )


def _artifact_digests(artifacts: dict[str, str]) -> dict[str, str]:
    return {
        str(name): content_fingerprint(content)
        for name, content in artifacts.items()
    }


def _differing_fields(
    body: AgentVersionRegistration,
    *,
    version: AgentVersion,
    stored_artifacts: dict[str, str],
    agent: Agent | None,
) -> list[str]:
    supplied = body.model_fields_set
    differing: list[str] = []

    if "code_hash" in supplied and body.code_hash != version.code_hash:
        differing.append("code_hash")

    if "config" in supplied and dict(body.config) != agent_settings(version.config):
        differing.append("config")

    if "requested_metrics" in supplied and body.requested_metrics != (
        version.config or {}
    ).get(REQUESTED_METRICS_KEY):
        differing.append("requested_metrics")

    for field_name, stored in (
        ("prompt_version", version.prompt_version),
        ("model_provider", version.model_provider),
        ("model_name", version.model_name),
        ("parent_version_id", version.parent_version_id),
    ):
        if field_name in supplied and getattr(body, field_name) != stored:
            differing.append(field_name)

    if "artifacts" in supplied:
        supplied_digests = {
            str(name).strip(): content_fingerprint(content)
            for name, content in body.artifacts.items()
        }
        for name in sorted(set(supplied_digests) | set(stored_artifacts)):
            if supplied_digests.get(name) != stored_artifacts.get(name):
                differing.append(f"artifacts.{name}")

    metadata = dict(agent.metadata_json or {}) if agent is not None else {}

    if (
        "agent_type" in supplied
        and body.agent_type is not None
        and metadata.get("agent_type") != body.agent_type
    ):
        differing.append("agent_type")

    if "capabilities" in supplied and list(
        metadata.get("capabilities") or ()
    ) != list(body.capabilities):
        differing.append("capabilities")

    return differing


def _metadata(
    body: AgentVersionRegistration,
    current: dict[str, object],
) -> dict[str, object]:
    """Merge the planning-relevant keys into ``agents.metadata``."""
    merged = dict(current)

    if body.agent_type is not None:
        merged["agent_type"] = body.agent_type

    if body.capabilities:
        merged["capabilities"] = list(body.capabilities)

    return merged


@router.post(
    "/evaluations/trigger",
    status_code=202,
    response_model=TriggerAccepted,
)
def trigger_evaluation(
    body: TriggerRequest,
    request: Request,
    session: Session = Depends(_session),
) -> TriggerAccepted:
    """Persist one durable evaluation job; return its execution id."""
    principal = tenant_principal(request, session)
    principal.require(Permission.EVALUATION_TRIGGER)
    version = AgentVersionRepository(session).get(
        body.agent_version_id,
        tenant_id=principal.tenant_id,
        unowned=principal.unowned,
    )

    if version is None:
        raise HTTPException(status_code=404, detail="Agent version not found")

    service = _trigger_service(request)

    try:
        plan = service.plan_for(
            body.agent_version_id,
            tenant_id=principal.tenant_id,
            unowned=principal.unowned,
        )
        started = service.begin(
            plan,
            tenant_id=principal.tenant_id,
            unowned=principal.unowned,
        )
    except TriggerNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    return TriggerAccepted(execution_id=started.execution_id)


@router.get("/executions/{execution_id}", response_model=ExecutionResponse)
def read_execution(
    request: Request,
    execution_id: str = Path(min_length=1, max_length=64),
    session: Session = Depends(_session),
) -> ExecutionResponse:
    """Report persisted orchestration status and the decision, when there is one."""
    principal = tenant_principal(request, session)
    execution = PersistedPlanExecutionRepository(session).get(
        execution_id,
        tenant_id=principal.tenant_id,
        unowned=principal.unowned,
    )

    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")

    decision = _decision_for(session, execution_id)

    return ExecutionResponse(
        execution_id=str(execution.execution_id),
        plan_id=str(execution.plan_id),
        status=_status(execution, decision),
        decision_id=(
            str(decision.policy_decision_id) if decision is not None else None
        ),
    )


@router.get(
    "/executions/{execution_id}/reliability-evidence",
    response_model=ReliabilityEvidenceResponse,
)
def read_reliability_evidence(
    request: Request,
    execution_id: str = Path(min_length=1, max_length=64),
    session: Session = Depends(_session),
) -> ReliabilityEvidenceResponse:
    """Read the persisted reliability annex, re-verifying its provenance."""
    principal = tenant_principal(request, session)
    execution = PersistedPlanExecutionRepository(session).get(
        execution_id,
        tenant_id=principal.tenant_id,
        unowned=principal.unowned,
    )

    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")

    bundles = PersistedEvidenceBundleRepository(session).list_for_execution(
        execution_id
    )

    if not bundles:
        raise HTTPException(
            status_code=404,
            detail="No evidence bundle exists for this execution.",
        )

    bundle = bundles[-1]
    context = dict(bundle.context or {})
    raw = context.get("reliability_evidence")

    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=409,
            detail="The evidence bundle has no reliability annex.",
        )

    refs = tuple(
        EvidenceReference.model_validate(item)
        for item in (bundle.evidence_refs or ())
    )

    if compute_snapshot_hash(evidence_refs=refs, context=context) != bundle.content_hash:
        raise HTTPException(
            status_code=409,
            detail="The evidence bundle does not match its recorded content hash.",
        )

    try:
        report = ReliabilityEvidenceReport.model_validate(raw)
        report.verify()

        if report.content_hash != context.get("reliability_evidence_hash"):
            raise ReliabilityEvidenceError(
                "The reliability annex hash does not match the bundle context.",
                code="reliability.context_hash",
            )
        if report.execution_id != execution_id:
            raise ReliabilityEvidenceError(
                "The reliability annex belongs to another execution.",
                code="reliability.execution",
            )

        verify_reliability_evidence(session, report)
    except ReliabilityEvidenceError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Reliability evidence is invalid: {exc}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Reliability evidence is invalid: {exc}",
        ) from exc

    return ReliabilityEvidenceResponse(
        execution_id=execution_id,
        bundle_id=str(bundle.bundle_id),
        evidence_bundle_content_hash=str(bundle.content_hash),
        reliability_evidence_hash=report.content_hash,
        report=report.model_dump(mode="json"),
    )


def _decision_for(
    session: Session,
    execution_id: str,
) -> PolicyDecision | None:
    bundles = PersistedEvidenceBundleRepository(session).list_for_execution(
        execution_id
    )
    bundle_ids = [str(bundle.bundle_id) for bundle in bundles]

    if not bundle_ids:
        return None

    statement = (
        select(PolicyDecision)
        .where(PolicyDecision.evidence_bundle_id.in_(bundle_ids))
        .order_by(PolicyDecision.decided_at.desc())
        .limit(1)
    )

    return session.scalar(statement)


def _matches_catalog(decision: PolicyDecision, version: str) -> bool:
    try:
        return outcome_for(PolicyRuleId(decision.rule_id), version) is PolicyOutcome(decision.outcome)
    except ValueError:
        return False


def _status(execution, decision: PolicyDecision | None) -> str:
    if execution.status == "failed":
        return "failed"

    if execution.status == "completed":
        outcome = str(decision.outcome) if decision is not None else ""

        if outcome in {"allowed", "blocked", "review", "inconclusive"}:
            if outcome == "allowed" and decision is not None:
                version = getattr(decision, "decision_semantics_version", None)
                if version in CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS:
                    if not _matches_catalog(decision, version):
                        return "failed"
                elif version != DECISION_SEMANTICS_VERSION:
                    return "failed"
            return outcome

        return "failed"

    return "running" if execution.evaluation_run_ids else "pending"


__all__ = ["router"]
