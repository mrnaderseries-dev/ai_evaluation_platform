from importlib import import_module

from .status import (
    DRAFT,
    FINALIZED,
    LIFECYCLE_METADATA_KEY,
    DatasetAlreadyFinalizedError,
    DatasetImmutableError,
    DatasetLifecycleError,
    DatasetNotFinalizedError,
    DatasetValidationError,
    is_finalized,
    lifecycle_status,
)

_LAZY_EXPORTS = {
    "AGENT_TASK_PROFILE": ".quality",
    "CLASSIFICATION_PROFILE": ".quality",
    "CaseChange": ".comparison",
    "DatasetQualityProfile": ".quality",
    "DatasetQualityReport": ".quality",
    "DatasetQualityService": ".quality",
    "DatasetVersionComparison": ".comparison",
    "DatasetVersionComparisonService": ".comparison",
    "GENERAL_PROFILE": ".quality",
    "QUALITY_PROFILES": ".quality",
    "QUESTION_ANSWER_PROFILE": ".quality",
    "QualityFinding": ".quality",
    "QualityFindingChange": ".comparison",
    "QualitySeverity": ".quality",
    "QualityStatus": ".quality",
    "RAG_PROFILE": ".quality",
    "TOOL_USE_PROFILE": ".quality",
    "compare_dataset_versions": ".comparison",
    "evaluate_dataset_quality": ".quality",
    "resolve_profile": ".quality",
}


def __getattr__(name: str):
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


__all__ = [
    "AGENT_TASK_PROFILE",
    "CLASSIFICATION_PROFILE",
    "CaseChange",
    "DRAFT",
    "FINALIZED",
    "DatasetAlreadyFinalizedError",
    "DatasetImmutableError",
    "DatasetLifecycleError",
    "DatasetNotFinalizedError",
    "DatasetQualityProfile",
    "DatasetQualityReport",
    "DatasetQualityService",
    "DatasetValidationError",
    "DatasetVersionComparison",
    "DatasetVersionComparisonService",
    "GENERAL_PROFILE",
    "LIFECYCLE_METADATA_KEY",
    "QUALITY_PROFILES",
    "QUESTION_ANSWER_PROFILE",
    "QualityFinding",
    "QualityFindingChange",
    "QualitySeverity",
    "QualityStatus",
    "RAG_PROFILE",
    "TOOL_USE_PROFILE",
    "compare_dataset_versions",
    "evaluate_dataset_quality",
    "is_finalized",
    "lifecycle_status",
    "resolve_profile",
]
