"""The cumulative component-evidence manifest for one execution.

The manifest is the bridge between the Expected Evaluation Matrix, the
Completion Barrier and the Policy Engine:

* it lists **every** expected component (required and optional) with its
  observed state, so "which components were expected, what happened to each"
  is answered from one object;
* it preserves each component's own evidence references and output signal ids
  instead of keeping only the last writer's output;
* its digest covers the matrix content hash plus every entry, so a bundle the
  Policy Engine consumes can be proven identical to the manifest that was
  verified when the barrier opened.

Rules this module deliberately follows:

* it never merges or rewrites component evidence — entries are per component;
* an empty output (no signals, no evidence references) is a *valid* recorded
  output and is represented as such, not as a missing entry;
* a component that never reported is present with ``MISSING`` rather than
  absent, so absent evidence and empty evidence cannot be confused.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .matrix import (
    SUCCESS_STATUSES,
    ComponentKind,
    ComponentStatus,
    ExpectedComponent,
    ExpectedEvaluationMatrix,
)

MANIFEST_SCHEMA_VERSION = "1.0"


@dataclass(frozen=True)
class ComponentEvidenceEntry:
    """One component's contribution to the cumulative evidence set."""

    component_id: str
    kind: ComponentKind
    required: bool
    status: ComponentStatus
    result_ref: str | None = None
    evidence_hash: str | None = None
    signal_ids: tuple[str, ...] = ()
    evidence_references: tuple[str, ...] = ()
    metric_names: tuple[str, ...] = ()
    error_category: str | None = None
    error_summary: str | None = None
    attempt_count: int = 0
    input_fingerprint: str | None = None
    dependency_keys: tuple[str, ...] = ()
    started_at: str | None = None
    completed_at: str | None = None
    provenance: dict[str, Any] = field(default_factory=dict)

    @property
    def succeeded(self) -> bool:
        return self.status in SUCCESS_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return {
            "component_id": self.component_id,
            "kind": self.kind.value,
            "required": self.required,
            "status": self.status.value,
            "result_ref": self.result_ref,
            "evidence_hash": self.evidence_hash,
            "signal_ids": list(self.signal_ids),
            "evidence_references": list(self.evidence_references),
            "metric_names": list(self.metric_names),
            "error_category": self.error_category,
            "error_summary": self.error_summary,
            "attempt_count": self.attempt_count,
            "input_fingerprint": self.input_fingerprint,
            "dependency_keys": list(self.dependency_keys),
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "provenance": dict(self.provenance),
        }


def build_component_evidence_manifest(
    *,
    matrix: ExpectedEvaluationMatrix,
    observations: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the manifest from observed component state.

    ``observations`` maps ``component_id`` to an object (or mapping) carrying
    ``status``, ``result_ref``, ``evidence_hash``, ``signal_ids``,
    ``evidence_references``, ``metric_names``, ``error_*``, ``attempt_count``,
    ``started_at`` and ``completed_at``. Expected components with no
    observation are recorded as ``MISSING``.
    """
    entries: list[ComponentEvidenceEntry] = []

    for component in sorted(matrix.components, key=lambda item: item.component_id):
        observed = observations.get(component.component_id)
        entries.append(_entry_for(component, observed))

    missing_required = [
        entry.component_id
        for entry in entries
        if entry.required and not entry.succeeded
    ]

    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "matrix_id": matrix.matrix_id,
        "matrix_content_hash": matrix.content_hash,
        "plan_id": matrix.plan_id,
        "execution_id": matrix.execution_id,
        "candidate_version_id": matrix.candidate_version_id,
        "baseline_version_id": matrix.baseline_version_id,
        "policy_version": matrix.policy_version,
        "policy_content_hash": matrix.policy_content_hash,
        "entries": [entry.to_dict() for entry in entries],
        "unsatisfied_required_components": missing_required,
        "complete": not missing_required,
    }
    payload["content_hash"] = manifest_content_hash(payload)
    return payload


def _entry_for(component: ExpectedComponent, observed: Any) -> ComponentEvidenceEntry:
    if observed is None:
        return ComponentEvidenceEntry(
            component_id=component.component_id,
            kind=component.kind,
            required=component.required,
            status=ComponentStatus.MISSING,
            input_fingerprint=component.input_fingerprint,
            dependency_keys=tuple(component.dependency_keys),
            error_category="NoComponentObservation",
            error_summary=(
                "The component is expected for this execution but never "
                "reported a state."
            ),
        )

    def read(name: str, default: Any = None) -> Any:
        if isinstance(observed, Mapping):
            return observed.get(name, default)
        return getattr(observed, name, default)

    raw_status = read("status", ComponentStatus.MISSING.value)
    try:
        status = (
            raw_status
            if isinstance(raw_status, ComponentStatus)
            else ComponentStatus(str(raw_status))
        )
    except ValueError:
        # An unknown status is not a success; fail closed.
        status = ComponentStatus.MISSING

    started_at = read("started_at")
    completed_at = read("completed_at")

    return ComponentEvidenceEntry(
        component_id=component.component_id,
        kind=component.kind,
        required=component.required,
        status=status,
        result_ref=read("result_ref"),
        evidence_hash=read("evidence_hash"),
        signal_ids=tuple(
            sorted(read("signal_ids") or read("output_signal_ids") or ())
        ),
        evidence_references=tuple(sorted(read("evidence_references") or ())),
        metric_names=tuple(sorted(read("metric_names") or ())),
        error_category=read("error_category") or read("error_type"),
        error_summary=read("error_summary") or read("error_message"),
        attempt_count=int(read("attempt_count") or 0),
        input_fingerprint=read("input_fingerprint")
        or component.input_fingerprint,
        dependency_keys=tuple(component.dependency_keys),
        started_at=_isoformat(started_at),
        completed_at=_isoformat(completed_at),
    )


def _isoformat(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def manifest_content_hash(manifest: Mapping[str, Any]) -> str:
    """SHA-256 over the manifest without its own ``content_hash`` field."""
    payload = {
        key: value
        for key, value in manifest.items()
        if key != "content_hash"
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def validate_manifest(
    manifest: Mapping[str, Any],
    matrix: ExpectedEvaluationMatrix,
) -> tuple[str, ...]:
    """Return problems that make the manifest unusable for a decision.

    The digest is re-derived here rather than trusted, so a manifest edited
    between stages is rejected. Required components must have succeeded; their
    evidence hash and result reference must be present. Optional failures are
    recorded but not treated as problems.
    """
    problems: list[str] = []

    if manifest.get("content_hash") != manifest_content_hash(manifest):
        problems.append("manifest.content_hash")

    if manifest.get("matrix_id") != matrix.matrix_id:
        problems.append("manifest.matrix")
    if manifest.get("matrix_content_hash") != matrix.content_hash:
        problems.append("manifest.matrix_content")
    if manifest.get("execution_id") != matrix.execution_id:
        problems.append("manifest.execution")
    if manifest.get("policy_version") != matrix.policy_version:
        problems.append("manifest.policy_version")

    entries = manifest.get("entries")
    if not isinstance(entries, list):
        return (*problems, "manifest.entries")

    declared = {component.component_id for component in matrix.components}
    seen: dict[str, dict[str, Any]] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            problems.append("manifest.entry")
            continue
        component_id = entry.get("component_id")
        if component_id not in declared:
            problems.append(f"manifest.entry:{component_id}")
            continue
        if component_id in seen:
            problems.append(f"manifest.duplicate:{component_id}")
            continue
        seen[component_id] = entry

    for component in matrix.required_components:
        entry = seen.get(component.component_id)
        if entry is None:
            problems.append(f"{component.component_id}.manifest")
            continue
        if entry.get("status") not in {s.value for s in SUCCESS_STATUSES}:
            problems.append(f"{component.component_id}.status")
            continue
        if not entry.get("result_ref"):
            problems.append(f"{component.component_id}.result")
        if not entry.get("evidence_hash"):
            problems.append(f"{component.component_id}.evidence")

    return tuple(problems)


__all__ = [
    "MANIFEST_SCHEMA_VERSION",
    "ComponentEvidenceEntry",
    "build_component_evidence_manifest",
    "manifest_content_hash",
    "validate_manifest",
]
