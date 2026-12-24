"""Signal-driven orchestration: detectors → signals → analysis → RCA → barrier.

The Expected Evaluation Matrix, the Completion Barrier and the evidence bundle
are owned by :mod:`ai_eval_platform.release`; this package only supplies the
stages that produce the evidence those components validate.
"""

from .orchestrator import (
    OrchestrationError,
    OrchestrationResult,
    SignalDrivenOrchestrator,
)
from .requirements import (
    CI_COMPONENT_ID,
    MEMORY_GATE_COMPONENT_ID,
    RCA_COMPONENT_ID,
    RELATIONSHIP_COMPONENT_ID,
    STATISTICAL_COMPONENT_ID,
    OrchestrationRequirements,
    detector_component_id,
)
from .signals import SignalScopeError, persist_detector_signals
from .stages import (
    CiStage,
    ComponentOutcome,
    DetectorBinding,
    DetectorStage,
    MemoryGateStage,
    RcaStage,
    RelationshipStage,
    Stage,
    StageContext,
    StatisticalStage,
    stages_for,
)

__all__ = [
    "CI_COMPONENT_ID",
    "MEMORY_GATE_COMPONENT_ID",
    "RCA_COMPONENT_ID",
    "RELATIONSHIP_COMPONENT_ID",
    "STATISTICAL_COMPONENT_ID",
    "CiStage",
    "ComponentOutcome",
    "DetectorBinding",
    "DetectorStage",
    "MemoryGateStage",
    "OrchestrationError",
    "OrchestrationRequirements",
    "OrchestrationResult",
    "RcaStage",
    "RelationshipStage",
    "SignalDrivenOrchestrator",
    "SignalScopeError",
    "Stage",
    "StageContext",
    "StatisticalStage",
    "detector_component_id",
    "persist_detector_signals",
    "stages_for",
]
