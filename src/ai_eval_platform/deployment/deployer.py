"""The deployment executor.

This is where an ``allowed`` policy decision stops being inert data. The
executor is the only thing that moves an artefact onto an environment, and it
refuses to do so unless:

* the decision outcome is ``allowed`` (``review`` and ``blocked`` never
  authorize);
* the decision's evidence bundle still verifies against its content hash;
* the recorded policy content hash still matches the persisted policy version;
* the artefact it would deploy is the candidate version the decision was made
  about.

Every rollout step is persisted with its health outcome, and an unhealthy or
unknown health result rolls the environment back to the artefact that was
serving before, recording that rollback as an audited step.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Protocol, Sequence

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.policy.rule_catalog import DEPLOYABLE_DECISION_SEMANTICS_VERSIONS, PolicyRuleId, category_for, outcome_for
from ai_eval_platform.release.domain import EvidenceReference, EvidenceSnapshot
from ai_eval_platform.storage.models import (
    Deployment,
    DeploymentAuthorization,
    DeploymentStep,
    utc_now,
)
from ai_eval_platform.storage.repositories import (
    DeploymentArtifactRepository,
    DeploymentAuthorizationRepository,
    DeploymentEnvironmentRepository,
    DeploymentRepository,
    DeploymentStepRepository,
    PersistedEvidenceBundleRepository,
    PolicyDecisionRepository,
    PolicyVersionRepository,
)

from .errors import (
    DeploymentAmbiguityError,
    DeploymentAuthorizationError,
    DeploymentError,
    DeploymentExecutionError,
    DeploymentRolledBackError,
)

from .health import (
    HealthCheckResult,
    HealthProbe,
    HealthStatus,
    probe_is_healthy,
)
from .registry import (
    ArtifactRegistry,
    DeploymentRegistryError,
    EnvironmentRegistry,
)
from .rollback import rollback_deployment

DEFAULT_CANARY_STEPS: tuple[int, ...] = (10, 50, 100)


def _require_current_semantics(decision) -> None:
    version = getattr(decision, "decision_semantics_version", None)
    if not version or version not in DEPLOYABLE_DECISION_SEMANTICS_VERSIONS:
        raise DeploymentAuthorizationError(
            f"Policy decision '{decision.policy_decision_id}' has unsupported "
            f"decision semantics version '{version}'; deployment is refused."
        )
    if not decision.rule_id:
        raise DeploymentAuthorizationError(
            f"Policy decision '{decision.policy_decision_id}' records no rule id; deployment is refused."
        )
    try:
        expected_outcome = outcome_for(PolicyRuleId(decision.rule_id), str(version))
        expected_category = category_for(PolicyRuleId(decision.rule_id), str(version))
    except Exception as exc:
        raise DeploymentAuthorizationError(
            f"Policy decision '{decision.policy_decision_id}' records unknown rule '{decision.rule_id}'; deployment is refused."
        ) from exc
    if expected_outcome.value != decision.outcome:
        raise DeploymentAuthorizationError(
            f"Policy decision '{decision.policy_decision_id}' outcome does not match catalog rule '{decision.rule_id}'; deployment is refused."
        )
    recorded_category = dict(decision.details or {}).get("rule_category")
    if recorded_category != expected_category.value:
        raise DeploymentAuthorizationError(
            f"Policy decision '{decision.policy_decision_id}' rule category does not match catalog; deployment is refused."
        )


class DeploymentTarget(Protocol):
    """The thing a deployment actually changes (load balancer, orchestrator...)."""

    def apply(
        self,
        *,
        environment_id: str,
        artifact_id: str,
        percentage: int,
    ) -> None: ...

    def restore(
        self,
        *,
        environment_id: str,
        artifact_id: str | None,
    ) -> None: ...


def _has_ambiguous_step(session: Any, deployment_id: str) -> bool:
    """True when a rollout step was interrupted with an unknown outcome."""
    steps = DeploymentStepRepository(session).list_for_deployment(deployment_id)
    return any(step.status == "applying" for step in steps)


class RecordingDeploymentTarget:
    """A target that records calls instead of changing infrastructure.

    Used by tests and dry runs; it performs no external effect but exercises the
    exact executor path, including rollback.
    """

    def __init__(self) -> None:
        self.applied: list[dict[str, Any]] = []
        self.restored: list[dict[str, Any]] = []

    def apply(
        self,
        *,
        environment_id: str,
        artifact_id: str,
        percentage: int,
    ) -> None:
        self.applied.append(
            {
                "environment_id": environment_id,
                "artifact_id": artifact_id,
                "percentage": percentage,
            }
        )

    def restore(
        self,
        *,
        environment_id: str,
        artifact_id: str | None,
    ) -> None:
        self.restored.append(
            {
                "environment_id": environment_id,
                "artifact_id": artifact_id,
            }
        )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _snapshot_from_row(row: Any) -> EvidenceSnapshot:
    return EvidenceSnapshot(
        schema_version=row.schema_version,
        plan_id=row.plan_id,
        execution_id=row.execution_id,
        system_id=row.system_id,
        candidate_version_id=row.candidate_version_id,
        baseline_version_id=row.baseline_version_id,
        evidence_refs=tuple(
            EvidenceReference.model_validate(item)
            for item in (row.evidence_refs or ())
        ),
        context=dict(row.context or {}),
        created_at=_as_utc(row.created_at),
        content_hash=row.content_hash,
    )


def _verified_snapshot(row: Any) -> EvidenceSnapshot:
    """Rehydrate a bundle, verify its hash and require validated evidence."""
    snapshot = _snapshot_from_row(row)
    snapshot.verify()

    report = (row.context or {}).get("validated_evidence_report")
    if not isinstance(report, dict):
        raise ValueError("the bundle carries no validated evidence report")
    if report.get("evidence_validation_status") != "valid":
        raise ValueError(
            "evidence validation status is "
            f"{report.get('evidence_validation_status')!r}"
        )
    if report.get("completeness_status") != "complete":
        raise ValueError(
            "evidence completeness status is "
            f"{report.get('completeness_status')!r}"
        )

    return snapshot


class DeploymentExecutor:
    """Authorizes and executes deployments from policy decisions."""

    def __init__(
        self,
        session_factory: Callable[[], Any],
        target: DeploymentTarget,
        health_probe: HealthProbe,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._target = target
        self._health_probe = health_probe
        self._clock = clock or utc_now

    # -- authorization ---------------------------------------------------

    def authorize(
        self,
        *,
        decision_id: str,
        environment_name: str,
    ) -> DeploymentAuthorization:
        """Turn an ``allowed`` decision into a deployable authorization.

        ``deployment_authorizations`` is unique on (decision, environment), so
        two concurrent requests converge on one row instead of producing two.
        """
        last_conflict: IntegrityError | None = None

        for _attempt in range(2):
            try:
                return self._authorize_once(
                    decision_id=decision_id,
                    environment_name=environment_name,
                )
            except IntegrityError as exc:
                last_conflict = exc
                continue

        raise DeploymentAuthorizationError(
            "A concurrent authorization request could not be resolved for "
            f"decision '{decision_id}' and environment '{environment_name}': "
            f"{last_conflict}"
        ) from last_conflict

    def _authorize_once(
        self,
        *,
        decision_id: str,
        environment_name: str,
    ) -> DeploymentAuthorization:
        with self._session_factory() as session:
            decision = PolicyDecisionRepository(session).get(decision_id)

            if decision is None:
                raise DeploymentAuthorizationError(
                    f"Policy decision '{decision_id}' does not exist."
                )

            if decision.outcome != "allowed":
                raise DeploymentAuthorizationError(
                    f"Policy decision '{decision_id}' has outcome "
                    f"'{decision.outcome}'; only an 'allowed' decision can "
                    "authorize a deployment."
                )

            _require_current_semantics(decision)

            if not decision.evidence_bundle_id:
                raise DeploymentAuthorizationError(
                    f"Policy decision '{decision_id}' references no evidence "
                    "bundle; the decision cannot be tied to evidence."
                )

            bundle = PersistedEvidenceBundleRepository(
                session
            ).get_required(decision.evidence_bundle_id)

            try:
                _verified_snapshot(bundle)
            except Exception as exc:
                raise DeploymentAuthorizationError(
                    f"Evidence bundle '{bundle.bundle_id}' no longer verifies; "
                    "the authorization is refused."
                ) from exc

            details = dict(decision.details or {})
            policy_content_hash = details.get("policy_content_hash")

            if not policy_content_hash:
                raise DeploymentAuthorizationError(
                    f"Policy decision '{decision_id}' does not record a policy "
                    "content hash."
                )

            policy_version = PolicyVersionRepository(
                session
            ).get_required(decision.policy_version_id)

            if policy_version.content_hash != policy_content_hash:
                raise DeploymentAuthorizationError(
                    "The persisted policy version no longer matches the hash "
                    "recorded in the decision."
                )

            candidate_version_id = (
                details.get("candidate_version_id")
                or bundle.candidate_version_id
            )

            if candidate_version_id != bundle.candidate_version_id:
                raise DeploymentAuthorizationError(
                    "The decision's candidate version does not match its "
                    "evidence bundle."
                )

            artifact = ArtifactRegistry(session).register(candidate_version_id)
            environment = EnvironmentRegistry(session).get_or_create(
                environment_name
            )

            authorizations = DeploymentAuthorizationRepository(session)
            existing = authorizations.find_for_decision(
                decision_id, environment.environment_id
            )

            if existing is not None:
                if existing.artifact_id != artifact.artifact_id:
                    raise DeploymentAuthorizationError(
                        "An authorization for this decision and environment "
                        "already exists for a different artefact."
                    )
                return existing

            return authorizations.create(
                DeploymentAuthorization(
                    policy_decision_id=decision_id,
                    plan_id=decision.plan_id,
                    evidence_bundle_id=bundle.bundle_id,
                    policy_content_hash=policy_content_hash,
                    artifact_id=artifact.artifact_id,
                    environment_id=environment.environment_id,
                    created_at=self._clock(),
                )
            )

    # -- execution -------------------------------------------------------

    def deploy(
        self,
        authorization_id: str,
        *,
        strategy: str = "full",
        steps: Sequence[int] | None = None,
    ) -> Deployment:
        """Execute the authorized rollout and return the persisted deployment."""
        rollout_steps = _rollout_steps(strategy, steps)

        with self._session_factory() as session:
            authorization = DeploymentAuthorizationRepository(
                session
            ).get_required(authorization_id)

            decision = PolicyDecisionRepository(session).get_required(
                authorization.policy_decision_id
            )

            if decision.outcome != "allowed":
                raise DeploymentAuthorizationError(
                    "The policy decision behind this authorization is no "
                    "longer 'allowed'; deployment is refused."
                )

            _require_current_semantics(decision)

            bundle = PersistedEvidenceBundleRepository(
                session
            ).get_required(authorization.evidence_bundle_id)

            try:
                snapshot = _verified_snapshot(bundle)
            except Exception as exc:
                raise DeploymentAuthorizationError(
                    "The evidence bundle behind this authorization no longer "
                    "verifies; deployment is refused."
                ) from exc

            artifact_row = DeploymentArtifactRepository(session).get_required(
                authorization.artifact_id
            )

            if snapshot.candidate_version_id != artifact_row.agent_version_id:
                raise DeploymentAuthorizationError(
                    "The authorized artefact is not the candidate version the "
                    "decision was made about."
                )

            try:
                registered = ArtifactRegistry(session).register(
                    artifact_row.agent_version_id
                )
            except DeploymentRegistryError as exc:
                raise DeploymentAuthorizationError(str(exc)) from exc

            if (
                registered.artifact_id != artifact_row.artifact_id
                or registered.content_hash != artifact_row.content_hash
            ):
                raise DeploymentAuthorizationError(
                    "The authorized artefact no longer matches its registered "
                    "digest."
                )

            deployments = DeploymentRepository(session)
            existing = deployments.find_latest_for_authorization(
                authorization_id
            )

            if existing is not None and existing.status == "deployed":
                return existing

            if existing is not None and existing.status in (
                "pending",
                "in_progress",
            ):
                if _has_ambiguous_step(session, existing.deployment_id):
                    raise DeploymentAmbiguityError(
                        existing.deployment_id,
                        "a rollout step is still 'applying', so the target may "
                        "or may not have received the change; reconcile it "
                        "before retrying or rolling back.",
                    )
                raise DeploymentExecutionError(
                    f"Deployment '{existing.deployment_id}' is already in "
                    "progress for this authorization."
                )

            environment = DeploymentEnvironmentRepository(
                session
            ).get_required(authorization.environment_id)

            try:
                deployment = deployments.create(
                    Deployment(
                        authorization_id=authorization_id,
                        environment_id=authorization.environment_id,
                        artifact_id=authorization.artifact_id,
                        previous_artifact_id=environment.current_artifact_id,
                        strategy=strategy.strip().lower(),
                        status="in_progress",
                        started_at=self._clock(),
                    )
                )
            except IntegrityError as exc:
                # uq_active_deployment_per_authorization /
                # uq_active_deployment_per_environment: another request won.
                raise DeploymentExecutionError(
                    "A concurrent rollout is already active for this "
                    "authorization or environment; a second deployment is "
                    "refused."
                ) from exc

            deployment_id = deployment.deployment_id
            environment_id = authorization.environment_id
            artifact_id = authorization.artifact_id

        for index, percentage in enumerate(rollout_steps, start=1):
            started_at = self._clock()

            # Persist the *intent* before the external side effect, so a crash
            # between the two leaves an auditable 'applying' step instead of a
            # silent gap.
            step_id = self._create_step(
                deployment_id=deployment_id,
                sequence=index,
                percentage=percentage,
                status="applying",
                health=HealthStatus.UNKNOWN,
                artifact_id=artifact_id,
                detail="applying artifact to the target",
                started_at=started_at,
            )

            try:
                self._target.apply(
                    environment_id=environment_id,
                    artifact_id=artifact_id,
                    percentage=percentage,
                )
            except Exception as exc:
                self._update_step(
                    step_id,
                    status="failed",
                    health=HealthStatus.UNKNOWN,
                    detail=f"the target rejected the apply: {exc}",
                )
                reason = f"rollout step {percentage}% failed: {exc}"
                rollback_deployment(
                    self._session_factory,
                    self._target,
                    deployment_id=deployment_id,
                    reason=reason,
                    clock=self._clock,
                )
                raise DeploymentRolledBackError(deployment_id, reason) from exc

            # The external change is now confirmed by the target, so the step
            # is no longer ambiguous; only its health is still undetermined.
            self._update_step(
                step_id,
                status="unknown",
                health=HealthStatus.UNKNOWN,
                detail="apply accepted by the target; health check pending",
            )

            try:
                health = self._health_probe.check(
                    environment_id=environment_id,
                    artifact_id=artifact_id,
                    percentage=percentage,
                )
            except Exception as exc:
                # A probe that cannot answer is not evidence of health.
                health = HealthCheckResult(
                    status=HealthStatus.UNKNOWN,
                    detail=f"health probe failed: {exc}",
                )

            healthy = probe_is_healthy(health)
            step_status = (
                "healthy"
                if healthy
                else (
                    "unhealthy"
                    if health.status is HealthStatus.UNHEALTHY
                    else "unknown"
                )
            )
            self._update_step(
                step_id,
                status=step_status,
                health=health.status,
                detail=health.detail,
            )

            if not healthy:
                reason = (
                    f"health check reported '{health.status.value}' at "
                    f"{percentage}%: {health.detail or 'no detail'}"
                )
                rollback_deployment(
                    self._session_factory,
                    self._target,
                    deployment_id=deployment_id,
                    reason=reason,
                    clock=self._clock,
                )
                raise DeploymentRolledBackError(deployment_id, reason)

        with self._session_factory() as session:
            # Compare-and-swap: only a deployment that is still in progress may
            # promote. If a rollback raced us, the artefact is NOT promoted.
            claimed = session.execute(
                update(Deployment)
                .where(
                    Deployment.deployment_id == deployment_id,
                    Deployment.status == "in_progress",
                )
                .values(status="deployed", completed_at=self._clock())
            ).rowcount

            if claimed != 1:
                session.expire_all()
                raise DeploymentExecutionError(
                    f"Deployment '{deployment_id}' changed state while the "
                    "rollout was finishing (for example a concurrent "
                    "rollback); the artefact was NOT promoted."
                )

            session.expire_all()

            environment = DeploymentEnvironmentRepository(
                session
            ).get_required(environment_id)
            environment.current_artifact_id = artifact_id

            session.flush()
            return DeploymentRepository(session).get_required(deployment_id)

    def _create_step(
        self,
        *,
        deployment_id: str,
        sequence: int,
        percentage: int,
        status: str,
        health: HealthStatus,
        artifact_id: str,
        detail: str,
        started_at: datetime,
    ) -> str:
        with self._session_factory() as session:
            step = DeploymentStepRepository(session).create(
                DeploymentStep(
                    deployment_id=deployment_id,
                    sequence=sequence,
                    percentage=percentage,
                    status=status,
                    health_status=health.value,
                    artifact_id=artifact_id,
                    detail=detail or None,
                    started_at=started_at,
                    completed_at=None,
                )
            )
            return step.step_id

    def _update_step(
        self,
        step_id: str,
        *,
        status: str,
        health: HealthStatus,
        detail: str,
    ) -> None:
        with self._session_factory() as session:
            step = session.get(DeploymentStep, step_id)

            if step is None:
                raise DeploymentExecutionError(
                    f"Rollout step '{step_id}' no longer exists; the rollout "
                    "state is inconsistent and the step cannot be recorded."
                )

            step.status = status
            step.health_status = health.value
            step.detail = detail or None
            step.completed_at = self._clock()
            session.flush()


def _rollout_steps(
    strategy: str,
    steps: Sequence[int] | None,
) -> tuple[int, ...]:
    normalized = (strategy or "").strip().lower()

    if normalized == "full":
        if steps is not None and tuple(steps) != (100,):
            raise DeploymentExecutionError(
                "A full rollout is a single 100% step."
            )
        return (100,)

    if normalized == "canary":
        chosen = tuple(steps) if steps is not None else DEFAULT_CANARY_STEPS

        if not chosen:
            raise DeploymentExecutionError(
                "A canary rollout needs at least one step."
            )
        if any(
            not isinstance(percentage, int)
            or percentage <= 0
            or percentage > 100
            for percentage in chosen
        ):
            raise DeploymentExecutionError(
                "Canary steps must be whole percentages between 1 and 100."
            )
        if list(chosen) != sorted(set(chosen)):
            raise DeploymentExecutionError(
                "Canary steps must be strictly ascending and unique."
            )
        if chosen[-1] != 100:
            raise DeploymentExecutionError(
                "A rollout must end at 100%; otherwise traffic is left split."
            )
        return chosen

    raise DeploymentExecutionError(
        f"Unknown rollout strategy '{strategy}'; supported: full, canary."
    )


__all__ = [
    "DEFAULT_CANARY_STEPS",
    "DeploymentAmbiguityError",
    "DeploymentAuthorizationError",
    "DeploymentError",
    "DeploymentExecutionError",
    "DeploymentExecutor",
    "DeploymentRolledBackError",
    "DeploymentTarget",
    "RecordingDeploymentTarget",
]
