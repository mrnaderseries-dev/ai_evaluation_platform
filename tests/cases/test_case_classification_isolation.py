"""Classification never sees evaluator output, and evaluators never see labels."""

from __future__ import annotations

import ast
import dataclasses
import json
import pathlib
import subprocess
import sys

import pytest

from ai_eval_platform.cases.classification import CASE_CLASSIFICATION_METADATA_KEY
from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.domain import EvaluationCriteria
from ai_eval_platform.evaluation.plan_executor import (
    EvaluationPlanExecutor,
    default_evaluators,
)
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.planning import AgentDescriptor, EvaluationPlanner
from ai_eval_platform.planning.planner import PlanRequest
from ai_eval_platform.planning.strategies import AgenticRAGStrategy, StrategyRegistry
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
)

from tests.evaluation.test_plan_executor import (
    AGENT_ID,
    DATASET_ID,
    DATASET_VERSION_ID,
    RecordingInvoker,
    StubEvaluator,
    _dataset_descriptor,
    declared_metrics,
)
from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    build_changes,
    engine,
    session_factory,
)

SRC = pathlib.Path("src/ai_eval_platform")
CASES = SRC / "cases"
EVALUATION = SRC / "evaluation"

ALLOWED_CASES_IMPORTS = frozenset(
    {"__future__", "collections", "collections.abc", "dataclasses", "enum", "typing", "itertools"}
)

FORBIDDEN_IN_CLOSURE_PREFIXES = (
    "ai_eval_platform.evaluation",
    "ai_eval_platform.storage",
    "ai_eval_platform.release",
    "ai_eval_platform.policy",
    "ai_eval_platform.statistics",
    "ai_eval_platform.infrastructure",
    "ai_eval_platform.orchestration",
    "ai_eval_platform.worker",
    "ai_eval_platform.api",
    "sqlalchemy",
    "httpx",
    "requests",
    "urllib3",
    "openai",
    "anthropic",
)

LABEL_FIELDS = ("case_classification", "reference_available", "derivable", "review_requirement")

CLASSIFICATION = {
    "risk": "HIGH",
    "reference_available": True,
    "derivable": True,
    "review_requirement": "EXPERT",
}


def _module_name(path: pathlib.Path) -> str:
    relative = path.with_suffix("").relative_to(SRC.parent)
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _resolved_imports(path: pathlib.Path) -> list[tuple[str, int]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = _module_name(path)
    if path.name != "__init__.py":
        package = package.rsplit(".", 1)[0]
    found: list[tuple[str, int]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            found.append((module, node.lineno))
            if not node.module or node.level:
                found.extend((f"{module}.{alias.name}", node.lineno) for alias in node.names)

    return found


def _python_files(root: pathlib.Path) -> list[pathlib.Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def test_the_resolver_sees_relative_imports():
    imports = {name for name, _ in _resolved_imports(EVALUATION / "target_builder.py")}

    assert "ai_eval_platform.evaluation.domain" in imports


def test_the_cases_package_exists_and_is_scanned():
    assert (CASES / "classification.py") in _python_files(CASES)


def test_the_cases_package_imports_only_the_standard_library_and_itself():
    offenders = [
        f"{path.name}:{lineno} -> {module}"
        for path in _python_files(CASES)
        for module, lineno in _resolved_imports(path)
        if module not in ALLOWED_CASES_IMPORTS and not module.startswith("ai_eval_platform.cases")
    ]

    assert offenders == []


def test_no_evaluation_module_imports_the_cases_package():
    offenders = [
        f"{path.relative_to(SRC)}:{lineno} -> {module}"
        for path in _python_files(EVALUATION)
        for module, lineno in _resolved_imports(path)
        if module == "ai_eval_platform.cases" or module.startswith("ai_eval_platform.cases.")
    ]

    assert offenders == []


def test_no_evaluation_module_names_the_classification_key():
    offenders = []
    for path in _python_files(EVALUATION):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and node.value == CASE_CLASSIFICATION_METADATA_KEY:
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")

    assert offenders == []


def test_importing_the_classifier_loads_no_evaluator_storage_or_model_client():
    code = (
        "import json, sys\n"
        "import ai_eval_platform.cases.classification\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120
    )
    loaded = json.loads(completed.stdout)

    offenders = [
        name
        for name in loaded
        if any(name == prefix or name.startswith(prefix + ".") for prefix in FORBIDDEN_IN_CLOSURE_PREFIXES)
    ]
    assert offenders == []
    assert sorted(name for name in loaded if name.startswith("ai_eval_platform")) == [
        "ai_eval_platform",
        "ai_eval_platform.cases",
        "ai_eval_platform.cases.classification",
    ]


def _case(metadata):
    return EvaluationCase(
        case_id="case-1",
        dataset_version_id="dsv",
        external_case_id="q1",
        question="What is 2 + 2?",
        expected_answer="4",
        metadata_json=metadata,
    )


def test_criteria_built_from_a_classified_case_carry_no_labels():
    criteria_payload = {"expected_context_sources": ["doc-1"], "max_latency_ms": 500}
    plain = EvaluationTargetBuilder.criteria_from_case(_case({"evaluation_criteria": criteria_payload}))
    classified = EvaluationTargetBuilder.criteria_from_case(
        _case({"evaluation_criteria": criteria_payload, CASE_CLASSIFICATION_METADATA_KEY: CLASSIFICATION})
    )

    assert classified == plain
    assert classified.metadata == {}
    rendered = repr(dataclasses.asdict(classified))
    for field in LABEL_FIELDS:
        assert field not in rendered


def test_a_classification_object_is_not_an_evaluation_criteria_field():
    with pytest.raises(ValueError, match="unknown fields"):
        EvaluationCriteria.from_case_metadata(
            {"evaluation_criteria": {CASE_CLASSIFICATION_METADATA_KEY: CLASSIFICATION}}
        )


class RecordingEvaluator:
    def __init__(self, inner, seen):
        self._inner = inner
        self._seen = seen
        self.metric_name = inner.metric_name

    @property
    def manifest(self):
        return self._inner.manifest

    def evaluate(self, target):
        self._seen.append(target)
        return self._inner.evaluate(target)


class KeywordRecordingInvoker(RecordingInvoker):
    def __init__(self):
        super().__init__()
        self.keywords: list[dict] = []

    def invoke(self, **kwargs):
        self.keywords.append(dict(kwargs))
        return super().invoke(**kwargs)


@pytest.fixture()
def classified_plan(session_factory):  # noqa: F811
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Executor Agent"))
        session.add(AgentVersion(agent_version_id=BASELINE_VERSION, agent_id=AGENT_ID, version=BASELINE_VERSION))
        session.add(AgentVersion(agent_version_id=CANDIDATE_VERSION, agent_id=AGENT_ID, version=CANDIDATE_VERSION))
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(
            DatasetVersion(dataset_version_id=DATASET_VERSION_ID, dataset_id=DATASET_ID, version="1", case_count=2)
        )
        for index, (question, answer) in enumerate((("What is 2 + 2?", "4"), ("What is 3 + 3?", "6")), start=1):
            session.add(
                EvaluationCase(
                    case_id=f"case-{index}",
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=f"q{index}",
                    question=question,
                    expected_answer=answer,
                    metadata_json={
                        "evaluation_criteria": {"expected_context_sources": ["doc-1"]},
                        CASE_CLASSIFICATION_METADATA_KEY: CLASSIFICATION,
                    },
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)

    planner = EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()]))
    return planner.plan(
        PlanRequest(
            agent=AgentDescriptor(
                agent_id=AGENT_ID,
                agent_type="agentic_rag",
                capabilities=frozenset({"retrieval", "grounding"}),
            ),
            changes=build_changes(),
            datasets=[_dataset_descriptor()],
        )
    )


def test_evaluators_and_the_agent_never_receive_labels_during_execution(session_factory, classified_plan):  # noqa: F811
    seen: list = []
    configured = {evaluator.metric_name for evaluator in default_evaluators()}
    stubs = tuple(StubEvaluator(metric) for metric in sorted(declared_metrics(classified_plan) - configured))
    invoker = KeywordRecordingInvoker()
    executor = EvaluationPlanExecutor(
        invoker=invoker,
        evaluators=tuple(RecordingEvaluator(inner, seen) for inner in default_evaluators() + stubs),
    )

    executor.execute(plan=classified_plan, execution_id="exec-classified", session_factory=session_factory)

    assert seen, "no evaluator was called"
    assert len(invoker.keywords) == 4
    for keywords in invoker.keywords:
        assert set(keywords) == {"agent_id", "agent_version_id", "agent_version", "question"}
        assert not any(field in repr(keywords) for field in LABEL_FIELDS)
    for target in seen:
        rendered = repr(target)
        for field in LABEL_FIELDS:
            assert field not in rendered, field
        assert "EXPERT" not in rendered
