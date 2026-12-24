"""Pure, fail-closed mapping of persisted-shaped inputs to CaseEvidence."""

from __future__ import annotations

import ast
import inspect
import itertools
import json
import pathlib

import pytest

from ai_eval_platform.cases import evidence as mapping
from ai_eval_platform.cases.classification import CaseClassificationError, Risk
from ai_eval_platform.cases.evidence import (
    CASE_EVIDENCE_MAPPING_VERSION,
    AgentRunRecord,
    CaseEvidenceError,
    ResultRecord,
    UnclassifiedCaseError,
    map_case_evidence,
)
from ai_eval_platform.cases.outcomes import (
    AgentExecution,
    CaseEvidence,
    CaseOutcome,
    CaseReasonCode,
    ClaimVerdict,
    ContextEvidence,
    MeasurementStatus,
    ReviewStatus,
    VerificationStatus,
    derive_case_outcome,
)

MAPPER_PATH = pathlib.Path("src/ai_eval_platform/cases/evidence.py")


def classified(risk="LOW", reference=True, derivable=False, review="NONE"):
    return {
        "case_classification": {
            "risk": risk,
            "reference_available": reference,
            "derivable": derivable,
            "review_requirement": review,
        }
    }


def judge_payload(verdicts=("SUPPORTED",), context_state="PRESENT", ids=None):
    ids = ids or [f"c{index}" for index in range(1, len(verdicts) + 1)]
    return {
        "status": "success",
        "value": None,
        "claim_support": {
            "extractor": {
                "claim_count": len(ids),
                "claims": [{"claim_id": claim_id, "text": f"Claim {claim_id}.", "multi_clause": False} for claim_id in ids],
            },
            "context_state": context_state,
            "judgments": [
                {"claim_id": claim_id, "verdict": verdict, "reason": "r", "quote": "", "quote_found": None, "verdict_last": True}
                for claim_id, verdict in zip(ids, verdicts, strict=True)
            ],
        },
    }


def run_record(status="completed", error_type=None, answer="The fee is 10 euros."):
    return AgentRunRecord(status=status, error_type=error_type, final_answer=answer)


def evaluator_set(*metrics):
    return {"evaluator_set": {metric: "0" * 64 for metric in metrics}}


def exact(passed=True, status="success"):
    return ResultRecord(passed=passed, metrics={"status": status, "value": 1.0 if passed else 0.0})


def judge(**fields):
    return ResultRecord(passed=None, metrics=judge_payload(**fields))


def mapped(metadata=None, run=None, run_metrics=None, results=None):
    return map_case_evidence(
        case_metadata=classified() if metadata is None else metadata,
        run=run_record() if run is None else run,
        evaluation_run_metrics=evaluator_set("exact_match", "claim_support") if run_metrics is None else run_metrics,
        results={"exact_match": exact(), "claim_support": judge()} if results is None else results,
    )


def test_the_mapping_version_is_explicit():
    assert CASE_EVIDENCE_MAPPING_VERSION == "case-evidence-mapping/1"


def test_all_ten_fields_are_sourced():
    evidence = mapped()
    assert isinstance(evidence, CaseEvidence)
    assert len(evidence.__dataclass_fields__) == 10
    assert evidence.classification.risk is Risk.LOW
    assert evidence.agent_execution is AgentExecution.COMPLETED
    assert evidence.measurement_status is MeasurementStatus.MEASURED
    assert evidence.judgment_required is True
    assert evidence.judge_validated is False
    assert evidence.claim_verdicts == (ClaimVerdict.SUPPORTED,)
    assert evidence.context_evidence is ContextEvidence.PRESENT
    assert evidence.verification_status is VerificationStatus.VERIFIED_CORRECT
    assert evidence.review_status is ReviewStatus.NOT_REQUIRED
    assert evidence.reviewer_available is False


@pytest.mark.parametrize("metadata", [{}, {"other": 1}])
def test_an_unclassified_case_never_enters(metadata):
    with pytest.raises(UnclassifiedCaseError):
        mapped(metadata=metadata)


def test_missing_metadata_is_unclassified():
    with pytest.raises(UnclassifiedCaseError):
        map_case_evidence(
            case_metadata=None,
            run=run_record(),
            evaluation_run_metrics=evaluator_set("exact_match"),
            results={"exact_match": exact()},
        )


@pytest.mark.parametrize(
    "metadata",
    [
        {"case_classification": None},
        {"case_classification": {"risk": "LOW"}},
        classified(risk="low"),
        classified(reference="yes"),
        "not a mapping",
    ],
)
def test_a_malformed_classification_is_refused_never_defaulted(metadata):
    with pytest.raises(CaseClassificationError):
        mapped(metadata=metadata)


def test_a_missing_run_record_is_refused():
    with pytest.raises(CaseEvidenceError):
        map_case_evidence(
            case_metadata=classified(), run=None, evaluation_run_metrics=evaluator_set("exact_match"), results={}
        )
    with pytest.raises(CaseEvidenceError):
        map_case_evidence(
            case_metadata=classified(),
            run={"status": "completed"},
            evaluation_run_metrics=evaluator_set("exact_match"),
            results={},
        )


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        (run_record(), AgentExecution.COMPLETED),
        (run_record(answer=None), AgentExecution.NO_OUTPUT),
        (run_record(answer="   "), AgentExecution.NO_OUTPUT),
        (run_record(answer=42), AgentExecution.NO_OUTPUT),
        (run_record(status="running"), AgentExecution.NO_OUTPUT),
        (run_record(status=None), AgentExecution.NO_OUTPUT),
        (run_record(status="failed"), AgentExecution.FAILED),
        (run_record(error_type="TimeoutError"), AgentExecution.FAILED),
        (run_record(status="failed", answer=None), AgentExecution.FAILED),
    ],
)
def test_agent_execution(run, expected):
    assert mapped(run=run).agent_execution is expected


@pytest.mark.parametrize(
    "run_metrics",
    [None, {}, {"evaluator_set": None}, {"evaluator_set": {}}, {"evaluator_set": ["claim_support"]}, "x", {"evaluator_set": {1: "h"}}],
)
def test_unreadable_required_metrics_are_unavailable_and_require_a_judgment(run_metrics):
    evidence = map_case_evidence(
        case_metadata=classified(), run=run_record(), evaluation_run_metrics=run_metrics, results={"exact_match": exact()}
    )
    assert evidence.measurement_status is MeasurementStatus.UNAVAILABLE
    assert evidence.judgment_required is True


def test_judgment_is_not_required_only_when_the_evaluator_set_omits_claim_support():
    evidence = mapped(run_metrics=evaluator_set("exact_match"), results={"exact_match": exact()})
    assert evidence.judgment_required is False
    assert evidence.measurement_status is MeasurementStatus.MEASURED
    assert evidence.claim_verdicts == ()


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ({"exact_match": exact(), "claim_support": judge()}, MeasurementStatus.MEASURED),
        ({"exact_match": exact()}, MeasurementStatus.PARTIAL),
        ({"exact_match": exact(), "claim_support": ResultRecord(None, {"status": "unavailable"})}, MeasurementStatus.PARTIAL),
        ({}, MeasurementStatus.UNAVAILABLE),
        ({"claim_support": ResultRecord(None, {"status": "unavailable"})}, MeasurementStatus.UNAVAILABLE),
        ({"exact_match": exact(), "claim_support": ResultRecord(None, {"status": "error"})}, MeasurementStatus.ERROR),
        ({"exact_match": exact(), "claim_support": ResultRecord(None, None)}, MeasurementStatus.ERROR),
        ({"exact_match": exact(), "claim_support": ResultRecord(None, {"status": "SUCCESS"})}, MeasurementStatus.ERROR),
        ({"exact_match": exact(), "claim_support": ResultRecord(None, {"status": "success"})}, MeasurementStatus.ERROR),
        ({"exact_match": exact(), "claim_support": {"status": "success"}}, MeasurementStatus.ERROR),
        ({"exact_match": ResultRecord(None, {"status": "success"}), "claim_support": judge()}, MeasurementStatus.ERROR),
        ({"exact_match": exact(), "claim_support": judge(), "latency": ResultRecord(None, {"status": "error"})}, MeasurementStatus.MEASURED),
    ],
)
def test_measurement_status(results, expected):
    assert mapped(results=results).measurement_status is expected


def test_an_unreadable_result_set_is_unavailable():
    assert mapped(results="not a mapping").measurement_status is MeasurementStatus.UNAVAILABLE


def test_verdicts_keep_claim_order_and_every_claim():
    evidence = mapped(results={"exact_match": exact(), "claim_support": judge(verdicts=("SUPPORTED", "NOT_SUPPORTED", "SUPPORTED"))})
    assert evidence.claim_verdicts == (ClaimVerdict.SUPPORTED, ClaimVerdict.NOT_SUPPORTED, ClaimVerdict.SUPPORTED)


def broken(mutate):
    payload = judge_payload(verdicts=("SUPPORTED", "CONTRADICTED"))
    mutate(payload["claim_support"])
    return ResultRecord(None, payload)


@pytest.mark.parametrize(
    "row",
    [
        ResultRecord(None, {"status": "error", "claim_support": judge_payload()["claim_support"]}),
        ResultRecord(None, {"status": "unavailable", "claim_support": judge_payload()["claim_support"]}),
        broken(lambda p: p["judgments"][1].update(verdict="MAYBE")),
        broken(lambda p: p["judgments"][1].update(verdict="supported")),
        broken(lambda p: p["judgments"][1].update(claim_id="c1")),
        broken(lambda p: p["judgments"].pop()),
        broken(lambda p: p["judgments"].clear()),
        broken(lambda p: p.update(judgments="SUPPORTED")),
        broken(lambda p: p.pop("judgments")),
        broken(lambda p: p["extractor"]["claims"].reverse()),
        broken(lambda p: p.pop("extractor")),
        broken(lambda p: p["judgments"].__setitem__(0, "SUPPORTED")),
        ResultRecord(None, {"status": "success", "claim_support": "x"}),
    ],
)
def test_a_failed_or_malformed_judge_row_gives_no_verdicts(row):
    evidence = mapped(results={"exact_match": exact(), "claim_support": row})
    assert evidence.claim_verdicts == ()
    assert evidence.measurement_status is not MeasurementStatus.MEASURED
    assert evidence.context_evidence is not ContextEvidence.PRESENT


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (judge(context_state="PRESENT"), ContextEvidence.PRESENT),
        (judge(context_state="TRUNCATED_UNKNOWN"), ContextEvidence.TRUNCATED_UNKNOWN),
        (judge(context_state="ABSENT"), ContextEvidence.ABSENT),
        (judge(context_state="present"), ContextEvidence.TRUNCATED_UNKNOWN),
        (judge(context_state=None), ContextEvidence.TRUNCATED_UNKNOWN),
        (ResultRecord(None, {"status": "unavailable", "claim_support": {"context_state": "ABSENT"}}), ContextEvidence.ABSENT),
        (ResultRecord(None, {"status": "error", "claim_support": {"context_state": "ABSENT"}}), ContextEvidence.ABSENT),
        (ResultRecord(None, {"status": "error", "claim_support": {"context_state": "PRESENT"}}), ContextEvidence.TRUNCATED_UNKNOWN),
        (ResultRecord(None, {"status": "unavailable"}), ContextEvidence.TRUNCATED_UNKNOWN),
        (None, ContextEvidence.TRUNCATED_UNKNOWN),
    ],
)
def test_context_evidence_is_never_present_from_silence(row, expected):
    results = {"exact_match": exact()}
    if row is not None:
        results["claim_support"] = row
    assert mapped(results=results).context_evidence is expected


def test_a_case_without_a_judge_is_not_given_present_context():
    evidence = mapped(run_metrics=evaluator_set("exact_match"), results={"exact_match": exact()})
    assert evidence.context_evidence is ContextEvidence.TRUNCATED_UNKNOWN


@pytest.mark.parametrize(
    ("metadata", "row", "expected"),
    [
        (classified(reference=True), exact(True), VerificationStatus.VERIFIED_CORRECT),
        (classified(reference=True), exact(False), VerificationStatus.VERIFIED_INCORRECT),
        (classified(reference=False, derivable=True), exact(True), VerificationStatus.VERIFIED_CORRECT),
        (classified(reference=True), None, VerificationStatus.NOT_VERIFIED),
        (classified(reference=True), exact(True, status="unavailable"), VerificationStatus.NOT_VERIFIED),
        (classified(reference=True), exact(True, status="error"), VerificationStatus.NOT_VERIFIED),
        (classified(reference=True), ResultRecord(None, {"status": "success"}), VerificationStatus.NOT_VERIFIED),
        (classified(reference=True), ResultRecord(1, {"status": "success"}), VerificationStatus.NOT_VERIFIED),
        (classified(reference=True), ResultRecord(True, None), VerificationStatus.NOT_VERIFIED),
        (classified(reference=True), {"passed": True}, VerificationStatus.NOT_VERIFIED),
        (classified(risk="MEDIUM", reference=False), exact(True), VerificationStatus.NOT_VERIFIABLE),
        (classified(risk="HIGH", reference=False), None, VerificationStatus.NOT_VERIFIABLE),
        (classified(risk="LOW", reference=False), None, VerificationStatus.NOT_REQUIRED),
        (classified(risk="LOW", reference=False), exact(False), VerificationStatus.NOT_REQUIRED),
    ],
)
def test_verification_status_covers_all_five_values(metadata, row, expected):
    results = {"claim_support": judge()}
    if row is not None:
        results["exact_match"] = row
    assert mapped(metadata=metadata, results=results).verification_status is expected


def test_the_review_axis_is_fixed_until_phase_four():
    for metadata in (classified(), classified(risk="HIGH"), classified(review="EXPERT")):
        evidence = mapped(metadata=metadata)
        assert evidence.review_status is ReviewStatus.NOT_REQUIRED
        assert evidence.reviewer_available is False


def test_there_is_no_way_to_mark_the_judge_validated():
    parameters = inspect.signature(map_case_evidence).parameters
    assert set(parameters) == {"case_metadata", "run", "evaluation_run_metrics", "results"}
    assert not any("valid" in name for name in parameters)


VERDICT_SETS = ((), ("SUPPORTED",), ("NOT_SUPPORTED",), ("CONTRADICTED",), ("AMBIGUOUS",), ("SUPPORTED", "CONTRADICTED"))


@pytest.mark.parametrize(
    ("risk", "reference", "review", "verdicts", "context", "verified", "required"),
    list(
        itertools.product(
            ("LOW", "MEDIUM", "HIGH"),
            (True, False),
            ("NONE", "GENERAL"),
            VERDICT_SETS,
            ("PRESENT", "ABSENT", "TRUNCATED_UNKNOWN"),
            (True, False, None),
            (True, False),
        )
    ),
)
def test_an_unvalidated_judge_never_decides_pass_or_fail(risk, reference, review, verdicts, context, verified, required):
    results = {}
    if verdicts:
        results["claim_support"] = judge(verdicts=verdicts, context_state=context)
    if verified is not None:
        results["exact_match"] = exact(verified)
    metrics = ("exact_match", "claim_support") if required else ("exact_match",)
    evidence = mapped(
        metadata=classified(risk=risk, reference=reference, review=review), run_metrics=evaluator_set(*metrics), results=results
    )
    assert evidence.judge_validated is False
    result = derive_case_outcome(evidence)
    assert CaseReasonCode.JUDGMENT_NOT_SUPPORTED not in result.reason_codes
    assert CaseReasonCode.JUDGMENT_CONTRADICTED not in result.reason_codes
    if required or verdicts:
        assert result.outcome is not CaseOutcome.PASS
        if result.outcome is CaseOutcome.FAIL:
            assert result.reason_codes == (CaseReasonCode.VERIFICATION_INCORRECT,)
        else:
            assert result.outcome is CaseOutcome.INCONCLUSIVE


def test_supported_verdicts_from_an_unvalidated_judge_are_inconclusive():
    evidence = mapped(metadata=classified(reference=False), results={"claim_support": judge()})
    result = derive_case_outcome(evidence)
    assert result.outcome is CaseOutcome.INCONCLUSIVE
    assert CaseReasonCode.JUDGE_NOT_VALIDATED in result.reason_codes


def test_the_mapper_reads_what_the_evaluator_writes():
    from ai_eval_platform.evaluation.domain import ContextSource, EvaluationContext, EvaluationTarget
    from ai_eval_platform.evaluation.evaluators.claim_support import ClaimSupportEvaluator
    from ai_eval_platform.evaluation.result_mapper import measurement_to_result

    class Model:
        model = "fake-judge"
        provider_host = "judge.invalid"

        def generate(self, prompt, *, temperature=0.0, max_tokens=None):
            return json.dumps(
                {
                    "c1": {"reason": "Stated.", "quote": "10 euros", "verdict": "SUPPORTED"},
                    "c2": {"reason": "Not stated.", "quote": "", "verdict": "NOT_SUPPORTED"},
                }
            )

    target = EvaluationTarget(
        run_id="run-1",
        context=EvaluationContext(
            input="What is the fee?",
            output="The fee is 10 euros. It is refundable.",
            context_source=ContextSource(source="retrieval", contents=("The fee is 10 euros.",)),
        ),
    )
    row = measurement_to_result(ClaimSupportEvaluator(Model()).evaluate(target), target)
    evidence = mapped(results={"exact_match": exact(), "claim_support": ResultRecord(row.passed, row.metrics)})
    assert evidence.claim_verdicts == (ClaimVerdict.SUPPORTED, ClaimVerdict.NOT_SUPPORTED)
    assert evidence.context_evidence is ContextEvidence.PRESENT
    assert evidence.measurement_status is MeasurementStatus.MEASURED


def test_the_mapper_is_pure():
    tree = ast.parse(MAPPER_PATH.read_text(encoding="utf-8"))
    modules = set()
    calls = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(("." * node.level) + (node.module or ""))
        elif isinstance(node, ast.Call):
            function = node.func
            calls.add(function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", ""))
    assert modules <= {"__future__", "collections.abc", "dataclasses", "typing", ".classification", ".outcomes"}
    assert not calls & {"open", "print", "eval", "exec", "now", "utcnow", "today", "time", "getenv", "derive_case_outcome"}
    assert "environ" not in MAPPER_PATH.read_text(encoding="utf-8")


def test_the_module_exports_its_names():
    assert set(mapping.__all__) == {
        "CASE_EVIDENCE_MAPPING_VERSION",
        "AgentRunRecord",
        "CaseEvidenceError",
        "ResultRecord",
        "UnclassifiedCaseError",
        "map_case_evidence",
    }
