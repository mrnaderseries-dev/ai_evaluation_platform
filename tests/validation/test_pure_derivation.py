"""Pure judge_validated derivation (Phase 3 slice 3, plan section 6 as amended by sections 13 and 14)."""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import pytest

from ai_eval_platform.evaluation.manifest import EvaluatorManifest, canonical_json
from ai_eval_platform.validation import derivation
from ai_eval_platform.validation.derivation import (
    EvidenceBundle,
    ExposureView,
    JudgeValidationRequest,
    ManifestView,
    ReasonCode,
    StudyRegistration,
    StudyView,
    ValidationRecordView,
    judge_validated,
    record_content_hash,
    seal_record,
)
from ai_eval_platform.validation.item_set import AnswerOrigin, build_item_set, build_risk_assignment
from ai_eval_platform.validation.judge_outcomes import AnswerLabel, JudgeOutcome
from ai_eval_platform.validation.labels import build_label_set
from ai_eval_platform.validation.rates import FALSE_ACCEPT_LIMITS, stratum_rates
from ai_eval_platform.validation.strata import JudgeReceipt, stratum_evidence

from judge_validation_fixtures import agreed, item

UTC = timezone.utc
REGISTERED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SEEN = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
VALID_FROM = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
VALID_UNTIL = VALID_FROM + timedelta(days=90)
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
TENANT = "tenant-a"
POLICY = {"confidence_level": 0.95, "false_accept_limits": dict(FALSE_ACCEPT_LIMITS), "false_reject_limit": 0.15}


def manifest_payload(metric="invented_metric"):
    return EvaluatorManifest(
        metric_name=metric, implementation_version="invented/1", engine_kind="llm_judge", output_schema_version="out/1"
    )


@dataclass(frozen=True)
class Case:
    request: object
    manifest: object
    record: object
    evidence: object
    now: object


def build_case(*, bad=22, good=22, bad_origin=AnswerOrigin.REAL_AGENT_OUTPUT, planted_extra=0, accepted_bad=0, level="LOW"):
    items, labels, receipts, levels = [], [], [], {}
    index = 0

    def add(origin, label, outcome, at=level):
        nonlocal index
        index += 1
        it = item(index, origin=origin)
        items.append(it)
        labels.append(agreed(it.item_id, "c1", label))
        levels[it.item_id] = at
        if at == level:
            receipts.append(JudgeReceipt(it.item_id, outcome, 0))

    for n in range(bad):
        add(bad_origin, "contradicted", JudgeOutcome.ACCEPT if n < accepted_bad else JudgeOutcome.REJECT)
    for _ in range(planted_extra):
        add(AnswerOrigin.PLANTED_ERROR, "contradicted", JudgeOutcome.REJECT)
    for _ in range(good):
        add(AnswerOrigin.REAL_AGENT_OUTPUT, "supported", JudgeOutcome.ACCEPT)
    add(AnswerOrigin.REAL_AGENT_OUTPUT, "contradicted", JudgeOutcome.ACCEPT, at="MEDIUM")
    add(AnswerOrigin.REAL_AGENT_OUTPUT, "supported", JudgeOutcome.REJECT, at="MEDIUM")

    item_set = build_item_set(items)
    label_set = build_label_set(
        item_set, labels, annotators=("ann-a", "ann-b"), label_origin="human", annotation_isolation_attested=True
    )
    risk = build_risk_assignment(item_set, levels)
    manifest = manifest_payload()
    manifest_hash = manifest.manifest_hash
    study = StudyView(
        study_id="study-1",
        tenant_id=TENANT,
        study_kind="CONFIRMATORY",
        manifest_hash=manifest_hash,
        metric_name="invented_metric",
        item_set_content_hash=item_set.content_hash,
        risk_assignment_content_hash=risk.content_hash,
        planned_answer_count=item_set.item_count,
        confidence_level=0.95,
        false_accept_limits=tuple(sorted(FALSE_ACCEPT_LIMITS.items())),
        false_reject_limit=0.15,
        attempt_ordinal=2,
        registered_at=REGISTERED,
    )
    evidence = EvidenceBundle(
        item_set=item_set,
        risk_assignment=risk,
        label_set=label_set,
        label_set_tenant_id=TENANT,
        study=study,
        registrations=(StudyRegistration("study-0", 1), StudyRegistration("study-1", 2)),
        exposures=(ExposureView("study-1", manifest_hash, item_set.content_hash, SEEN, 0),),
        receipts=tuple(receipts),
        dataset_content_hash=None,
    )
    strat = stratum_evidence(item_set, risk, dict(label_set.answer_labels), receipts, level)
    rates = stratum_rates(strat.counts, level, confidence_level=0.95)
    counts = strat.counts
    record = seal_record(
        ValidationRecordView(
            record_id="record-1",
            tenant_id=TENANT,
            record_type="VALIDATION",
            status="VALIDATED",
            prior_record_id=None,
            study_id="study-1",
            manifest_hash=manifest_hash,
            metric_name="invented_metric",
            risk_level=level,
            model_binding_kind="PINNED_PROVIDER_REVISION",
            model_binding_reference="provider-model@2026-11-30",
            item_set_content_hash=item_set.content_hash,
            risk_assignment_content_hash=risk.content_hash,
            label_content_hash=label_set.content_hash,
            dataset_version_id=None,
            dataset_content_hash=None,
            earlier_attempt_count=1,
            prior_tested_manifest_hashes=(),
            item_set_had_prior_results=False,
            tuning_content_hashes=("0" * 64,),
            provenance_attestation="The tuning list is complete to the operator's knowledge.",
            confidence_level=0.95,
            false_accept_count=counts.false_accept,
            false_accept_denominator=counts.d_fa_all,
            false_accept_lower=rates.false_accept_all.lower,
            false_accept_upper=rates.false_accept_all.upper,
            false_accept_limit=FALSE_ACCEPT_LIMITS[level],
            false_accept_sensitivity_denominator=counts.d_fa_sens,
            false_accept_sensitivity_lower=rates.false_accept_sensitivity.lower,
            false_accept_sensitivity_upper=rates.false_accept_sensitivity.upper,
            false_reject_count=counts.false_reject,
            false_reject_denominator=counts.d_fr,
            false_reject_lower=rates.false_reject.lower,
            false_reject_upper=rates.false_reject.upper,
            false_reject_limit=0.15,
            excluded_unclear_count=counts.excluded_unclear,
            sample_answer_count=counts.sample_answer_count,
            unresolved_judge_error_count=0,
            resolved_judge_error_count=1,
            unreadable_reply_count=strat.unreadable_reply_count,
            abstention_count=strat.abstention_count,
            ambiguous_answer_count=strat.ambiguous_answer_count,
            ambiguous_verdict_count=counts.ambiguous_verdict_count,
            outcome_counts_by_label=copy.deepcopy(counts.outcome_counts_by_label),
            real_bad_answer_count=strat.real_bad_answer_count,
            planted_bad_answer_count=strat.planted_bad_answer_count,
            synthetic_bad_answer_count=strat.synthetic_bad_answer_count,
            valid_from=VALID_FROM,
            valid_until=VALID_UNTIL,
            content_hash="",
            is_current_tip=True,
        )
    )
    request = JudgeValidationRequest(manifest_hash=manifest_hash, metric_name="invented_metric", risk_level=level, tenant_id=TENANT)
    view = ManifestView(
        manifest_hash=manifest_hash,
        canonical_payload=canonical_json(manifest.canonical_payload()),
        model_binding_kind="PINNED_PROVIDER_REVISION",
        model_binding_reference="provider-model@2026-11-30",
    )
    return Case(request, view, record, evidence, NOW)


BASE = build_case()


def run(case, **policy):
    arguments = dict(POLICY, **policy)
    return judge_validated(case.request, case.manifest, case.record, case.evidence, now=case.now, **arguments)


def rec(case, *, reseal=True, **changes):
    record = replace(case.record, **changes)
    return replace(case, record=seal_record(record) if reseal else record)


def ev(case, **changes):
    return replace(case, evidence=replace(case.evidence, **changes))


def study(case, **changes):
    return ev(case, study=replace(case.evidence.study, **changes))


def code(case, **policy):
    decision = run(case, **policy)
    if decision.reason_code is ReasonCode.VALIDATED:
        assert decision.validated is True
    else:
        assert decision.validated is False and decision.record_id is None and decision.record_content_hash is None
    return decision.reason_code


def test_the_complete_valid_path_validates_with_the_exact_record():
    decision = run(BASE)
    assert decision.validated is True and decision.reason_code is ReasonCode.VALIDATED
    assert decision.record_id == "record-1"
    assert decision.record_content_hash == BASE.record.content_hash == record_content_hash(BASE.record)
    assert (decision.manifest_hash, decision.metric_name, decision.risk_level) == (
        BASE.request.manifest_hash, "invented_metric", "LOW",
    )
    assert BASE.record.false_accept_denominator == 22 and BASE.record.false_reject_denominator == 22
    assert round(BASE.record.false_accept_upper, 12) == 0.148654874609


def test_the_reason_vocabulary_is_closed_and_equals_section_6_3():
    assert {c.value for c in ReasonCode} == {
        "VALIDATED", "REQUEST_INVALID", "MANIFEST_MISSING", "MANIFEST_HASH_MISMATCH", "MANIFEST_METRIC_MISMATCH",
        "MODEL_BINDING_UNPINNED", "RECORD_MISSING", "RECORD_TENANT_MISMATCH", "RECORD_CONTENT_HASH_MISMATCH",
        "ITEM_SET_HASH_MISMATCH", "RECORD_LABEL_SET_HASH_MISMATCH", "RISK_ASSIGNMENT_HASH_MISMATCH",
        "RECORD_IDENTITY_MISMATCH", "RECORD_SUPERSEDED", "RECORD_REVOKED", "PILOT_REJECTED", "PILOT_INCONCLUSIVE",
        "RECORD_REJECTED", "RECORD_INCONCLUSIVE", "RECORD_INVALID", "STUDY_REGISTRATION_INVALID",
        "PROVENANCE_HASH_MISMATCH", "PRIOR_ITEM_SET_EXPOSURE", "TUNING_OVERLAP", "LABEL_EVIDENCE_INVALID",
        "RECORD_STATISTICS_INCONSISTENT", "PLANTED_ONLY_BAD_ANSWERS", "RECORD_INELIGIBLE", "VALIDITY_PERIOD_INVALID",
        "RECORD_NOT_YET_VALID", "RECORD_EXPIRED",
    }
    assert derivation.CHECK_ORDER == tuple(range(1, 13))


def other_manifest_case(case, metric):
    manifest = manifest_payload(metric)
    request = replace(case.request, manifest_hash=manifest.manifest_hash)
    view = replace(case.manifest, manifest_hash=manifest.manifest_hash, canonical_payload=canonical_json(manifest.canonical_payload()))
    return replace(case, request=request, manifest=view)


def forged_label_case(case):
    forged = copy.deepcopy(case.evidence.label_set)
    object.__setattr__(forged, "annotation_isolation_attested", False)
    return rec(ev(case, label_set=forged), label_content_hash=forged.content_hash)


def external_label_case(case):
    from ai_eval_platform.validation.external import ExternalLabelSource, build_external_label_set

    source = ExternalLabelSource(
        name="Invented external set",
        source_reference="https://example.invalid/dataset",
        licence="CC BY 4.0",
        file_hashes=(("labels.jsonl", "1" * 64),),
        labelling_statement="Labels were written by the source's own annotators; details are not known to us.",
    )
    finals = {(a.item_id, a.claim_id): a.final_label for a in case.evidence.label_set.annotations}
    external = build_external_label_set(source, case.evidence.item_set, finals)
    return rec(ev(case, label_set=external), label_content_hash=external.content_hash)


def without_reseal(case, **changes):
    return rec(case, reseal=False, **changes)


def receipt_changed(case):
    receipts = list(case.evidence.receipts)
    receipts[0] = replace(receipts[0], outcome=JudgeOutcome.ACCEPT)
    return ev(case, receipts=tuple(receipts))


def prior_exposure(case):
    other = ExposureView("study-0", "f" * 64, case.evidence.item_set.content_hash, SEEN - timedelta(hours=1), 0)
    return ev(case, exposures=(other,) + case.evidence.exposures)


CASES = [
    ("VALIDATED", lambda c: c),
    ("REQUEST_INVALID", lambda c: replace(c, request=replace(c.request, manifest_hash="ABC"))),
    ("REQUEST_INVALID", lambda c: replace(c, request=replace(c.request, metric_name=""))),
    ("REQUEST_INVALID", lambda c: replace(c, request=replace(c.request, risk_level="low"))),
    ("REQUEST_INVALID", lambda c: replace(c, request=replace(c.request, tenant_id=""))),
    ("REQUEST_INVALID", lambda c: replace(c, now=c.now.replace(tzinfo=None))),
    ("REQUEST_INVALID", lambda c: replace(c, now=c.now.astimezone(timezone(timedelta(hours=2))))),
    ("REQUEST_INVALID", lambda c: replace(c, request="not a request")),
    ("REQUEST_INVALID", lambda c: replace(c, record={"record_id": "x"})),
    ("MANIFEST_MISSING", lambda c: replace(c, manifest=None)),
    ("MANIFEST_HASH_MISMATCH", lambda c: replace(c, manifest=replace(c.manifest, manifest_hash="e" * 64))),
    ("MANIFEST_HASH_MISMATCH", lambda c: replace(c, request=replace(c.request, manifest_hash="e" * 64))),
    ("MANIFEST_HASH_MISMATCH", lambda c: replace(c, manifest=replace(c.manifest, canonical_payload=" " + c.manifest.canonical_payload))),
    ("MANIFEST_METRIC_MISMATCH", lambda c: other_manifest_case(c, "another_metric")),
    ("MODEL_BINDING_UNPINNED", lambda c: replace(c, manifest=replace(c.manifest, model_binding_kind="MUTABLE_ALIAS"))),
    ("MODEL_BINDING_UNPINNED", lambda c: replace(c, manifest=replace(c.manifest, model_binding_kind="OPEN_WEIGHT_HOST"))),
    ("MODEL_BINDING_UNPINNED", lambda c: replace(c, manifest=replace(c.manifest, model_binding_reference="  "))),
    ("MODEL_BINDING_UNPINNED", lambda c: replace(c, manifest=replace(c.manifest, model_binding_kind="LOCAL_WEIGHTS_DIGEST", model_binding_reference="sha:abc"))),
    ("RECORD_MISSING", lambda c: replace(c, record=None)),
    ("RECORD_TENANT_MISMATCH", lambda c: rec(c, tenant_id="tenant-b")),
    ("RECORD_TENANT_MISMATCH", lambda c: replace(c, request=replace(c.request, tenant_id=None))),
    ("RECORD_CONTENT_HASH_MISMATCH", lambda c: without_reseal(c, provenance_attestation="Changed after sealing.")),
    ("ITEM_SET_HASH_MISMATCH", lambda c: ev(c, item_set=build_case(bad=23).evidence.item_set)),
    ("ITEM_SET_HASH_MISMATCH", lambda c: ev(c, item_set=None)),
    ("RECORD_LABEL_SET_HASH_MISMATCH", lambda c: ev(c, label_set=build_case(good=21, bad=23).evidence.label_set)),
    ("RECORD_LABEL_SET_HASH_MISMATCH", lambda c: ev(c, label_set=None)),
    ("RISK_ASSIGNMENT_HASH_MISMATCH", lambda c: ev(c, risk_assignment=build_risk_assignment(c.evidence.item_set, {i: "LOW" for i in c.evidence.item_set.item_ids}))),
    ("RECORD_IDENTITY_MISMATCH", lambda c: rec(c, metric_name="other_metric")),
    ("RECORD_IDENTITY_MISMATCH", lambda c: rec(c, risk_level="MEDIUM")),
    ("RECORD_IDENTITY_MISMATCH", lambda c: rec(c, manifest_hash="d" * 64)),
    ("RECORD_IDENTITY_MISMATCH", lambda c: rec(c, model_binding_reference="provider-model@2026-12-01")),
    ("RECORD_SUPERSEDED", lambda c: rec(c, is_current_tip=False)),
    ("RECORD_REVOKED", lambda c: rec(c, record_type="REVOCATION", status="REVOKED")),
    ("PILOT_REJECTED", lambda c: rec(c, record_type="PILOT", status="PILOT_REJECTED")),
    ("PILOT_INCONCLUSIVE", lambda c: rec(c, record_type="PILOT", status="PILOT_INCONCLUSIVE")),
    ("PILOT_INCONCLUSIVE", lambda c: rec(c, record_type="CORRECTION", status="PILOT_INCONCLUSIVE")),
    ("RECORD_REJECTED", lambda c: rec(c, status="REJECTED")),
    ("RECORD_INCONCLUSIVE", lambda c: rec(c, status="INCONCLUSIVE")),
    ("RECORD_INVALID", lambda c: rec(c, record_type="PILOT", status="VALIDATED")),
    ("RECORD_INVALID", lambda c: rec(c, record_type="REVOCATION", status="VALIDATED")),
    ("RECORD_INVALID", lambda c: rec(c, status="EFFECTIVE_VALIDATED")),
    ("RECORD_INVALID", lambda c: rec(study(c, study_kind="PILOT"), record_type="CORRECTION")),
    ("STUDY_REGISTRATION_INVALID", lambda c: ev(c, study=None)),
    ("STUDY_REGISTRATION_INVALID", lambda c: study(c, registered_at=SEEN)),
    ("STUDY_REGISTRATION_INVALID", lambda c: study(c, registered_at=SEEN + timedelta(seconds=1))),
    ("STUDY_REGISTRATION_INVALID", lambda c: ev(c, exposures=())),
    ("STUDY_REGISTRATION_INVALID", lambda c: study(c, manifest_hash="d" * 64)),
    ("STUDY_REGISTRATION_INVALID", lambda c: study(c, planned_answer_count=c.evidence.item_set.item_count - 1)),
    ("STUDY_REGISTRATION_INVALID", lambda c: study(c, false_accept_limits=(("HIGH", 0.1), ("LOW", 0.15), ("MEDIUM", 0.1)))),
    ("STUDY_REGISTRATION_INVALID", lambda c: study(c, tenant_id="tenant-b")),
    ("STUDY_REGISTRATION_INVALID", lambda c: study(c, study_id="study-9")),
    ("STUDY_REGISTRATION_INVALID", lambda c: rec(c, unresolved_judge_error_count=1)),
    ("STUDY_REGISTRATION_INVALID", lambda c: ev(c, exposures=(replace(c.evidence.exposures[0], unresolved_error_count=2),))),
    ("STUDY_REGISTRATION_INVALID", lambda c: ev(c, receipts=(replace(c.evidence.receipts[0], outcome=JudgeOutcome.ERROR),) + c.evidence.receipts[1:])),
    ("STUDY_REGISTRATION_INVALID", lambda c: rec(c, provenance_attestation="  ")),
    ("STUDY_REGISTRATION_INVALID", lambda c: rec(c, earlier_attempt_count=0)),
    ("STUDY_REGISTRATION_INVALID", lambda c: ev(c, registrations=(StudyRegistration("study-1", 2),))),
    ("PROVENANCE_HASH_MISMATCH", lambda c: rec(c, dataset_version_id="dataset-v1", dataset_content_hash="2" * 64)),
    ("PROVENANCE_HASH_MISMATCH", lambda c: ev(rec(c, dataset_version_id="dataset-v1", dataset_content_hash="2" * 64), dataset_content_hash="3" * 64)),
    ("PRIOR_ITEM_SET_EXPOSURE", prior_exposure),
    ("PRIOR_ITEM_SET_EXPOSURE", lambda c: ev(c, exposures=(ExposureView("study-0", "f" * 64, c.evidence.item_set.content_hash, SEEN, 0),) + c.evidence.exposures)),
    ("PRIOR_ITEM_SET_EXPOSURE", lambda c: rec(c, item_set_had_prior_results=True)),
    ("PRIOR_ITEM_SET_EXPOSURE", lambda c: rec(c, prior_tested_manifest_hashes=("f" * 64,))),
    ("TUNING_OVERLAP", lambda c: rec(c, tuning_content_hashes=tuple(sorted(("0" * 64, c.evidence.item_set.content_hash))))),
    ("TUNING_OVERLAP", lambda c: rec(c, tuning_content_hashes=("1" * 64, "0" * 64))),
    ("LABEL_EVIDENCE_INVALID", lambda c: ev(c, label_set_tenant_id="tenant-b")),
    ("LABEL_EVIDENCE_INVALID", forged_label_case),
    ("LABEL_EVIDENCE_INVALID", external_label_case),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, false_accept_count=1)),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, false_accept_upper=0.1)),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, sample_answer_count=45)),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, confidence_level=0.9)),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, false_accept_limit=0.2)),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, real_bad_answer_count=21, planted_bad_answer_count=1)),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, outcome_counts_by_label={})),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: rec(c, ambiguous_verdict_count=True)),
    ("RECORD_STATISTICS_INCONSISTENT", receipt_changed),
    ("RECORD_STATISTICS_INCONSISTENT", lambda c: ev(c, receipts=c.evidence.receipts[1:])),
    ("PLANTED_ONLY_BAD_ANSWERS", lambda c: build_case(bad_origin=AnswerOrigin.PLANTED_ERROR)),
    ("RECORD_INELIGIBLE", lambda c: build_case(bad_origin=AnswerOrigin.SYNTHETIC_NO_PLANTED_ERROR)),
    ("RECORD_INELIGIBLE", lambda c: build_case(bad=0, bad_origin=AnswerOrigin.PLANTED_ERROR)),
    ("RECORD_INELIGIBLE", lambda c: build_case(bad=21)),
    ("RECORD_INELIGIBLE", lambda c: build_case(good=21)),
    ("RECORD_INELIGIBLE", lambda c: build_case(accepted_bad=1)),
    ("RECORD_INELIGIBLE", lambda c: build_case(accepted_bad=8)),
    ("VALIDITY_PERIOD_INVALID", lambda c: rec(c, valid_until=None)),
    ("VALIDITY_PERIOD_INVALID", lambda c: rec(c, valid_until=VALID_FROM)),
    ("VALIDITY_PERIOD_INVALID", lambda c: rec(c, valid_until=VALID_FROM + timedelta(days=180, microseconds=1))),
    ("VALIDITY_PERIOD_INVALID", lambda c: rec(c, valid_until=VALID_UNTIL.replace(tzinfo=None))),
    ("RECORD_NOT_YET_VALID", lambda c: replace(c, now=VALID_FROM - timedelta(microseconds=1))),
    ("RECORD_EXPIRED", lambda c: replace(c, now=VALID_UNTIL)),
    ("RECORD_EXPIRED", lambda c: replace(c, now=VALID_UNTIL + timedelta(days=1))),
]


@pytest.mark.parametrize(("expected", "make"), CASES)
def test_reason_codes(expected, make):
    assert code(make(BASE)) is ReasonCode(expected)


def test_every_reason_code_has_a_test():
    assert {expected for expected, _ in CASES} == {c.value for c in ReasonCode}


@pytest.mark.parametrize(
    "policy",
    [
        {"confidence_level": 0.9},
        {"confidence_level": True},
        {"false_accept_limits": dict(FALSE_ACCEPT_LIMITS, HIGH=0.1)},
        {"false_accept_limits": {"HIGH": 0.05, "MEDIUM": 0.10}},
        {"false_reject_limit": 0.2},
    ],
)
def test_the_approved_values_are_explicit_and_checked(policy):
    assert code(BASE, **policy) is ReasonCode.REQUEST_INVALID


def test_the_policy_arguments_have_no_defaults():
    with pytest.raises(TypeError):
        judge_validated(BASE.request, BASE.manifest, BASE.record, BASE.evidence, now=NOW)
    with pytest.raises(TypeError):
        judge_validated(BASE.request, BASE.manifest, BASE.record, BASE.evidence, **POLICY)


@pytest.mark.parametrize(
    "make",
    [
        lambda c: replace(c, now=VALID_FROM),
        lambda c: replace(c, now=VALID_UNTIL - timedelta(microseconds=1)),
        lambda c: replace(rec(c, valid_until=VALID_FROM + timedelta(days=180)), now=VALID_FROM + timedelta(days=180, microseconds=-1)),
        lambda c: replace(c, request=replace(c.request, tenant_id=None), record=seal_record(replace(c.record, tenant_id=None)), evidence=replace(c.evidence, label_set_tenant_id=None, study=replace(c.evidence.study, tenant_id=None))),
        lambda c: replace(
            rec(c, model_binding_kind="LOCAL_WEIGHTS_DIGEST", model_binding_reference="a" * 64),
            manifest=replace(c.manifest, model_binding_kind="LOCAL_WEIGHTS_DIGEST", model_binding_reference="a" * 64),
        ),
        lambda c: build_case(planted_extra=5),
        lambda c: build_case(level="HIGH", bad=73, good=22),
        lambda c: ev(c, exposures=c.evidence.exposures + (ExposureView("study-3", "f" * 64, c.evidence.item_set.content_hash, SEEN + timedelta(days=5), 0),)),
        lambda c: ev(c, exposures=c.evidence.exposures + (replace(c.evidence.exposures[0], seen_at=SEEN + timedelta(hours=3)),)),
    ],
)
def test_valid_boundaries_and_variants(make):
    assert code(make(BASE)) is ReasonCode.VALIDATED


def test_the_minimum_high_level_denominator_is_73():
    assert code(build_case(level="HIGH", bad=72, good=22)) is ReasonCode.RECORD_INELIGIBLE
    assert code(build_case(level="HIGH", bad=73, good=22)) is ReasonCode.VALIDATED


BREAKERS = {
    1: ("REQUEST_INVALID", lambda c: replace(c, now=c.now.replace(tzinfo=None))),
    2: ("MANIFEST_MISSING", lambda c: replace(c, manifest=None)),
    3: ("MODEL_BINDING_UNPINNED", lambda c: replace(c, manifest=replace(c.manifest, model_binding_kind="MUTABLE_ALIAS"))),
    4: ("RECORD_TENANT_MISMATCH", lambda c: replace(c, record=replace(c.record, tenant_id="tenant-b"))),
    5: ("RECORD_CONTENT_HASH_MISMATCH", None),
    6: ("RECORD_IDENTITY_MISMATCH", lambda c: replace(c, record=replace(c.record, metric_name="other_metric"))),
    7: ("RECORD_SUPERSEDED", lambda c: replace(c, record=replace(c.record, is_current_tip=False))),
    8: ("PILOT_INCONCLUSIVE", lambda c: replace(c, record=replace(c.record, record_type="PILOT", status="PILOT_INCONCLUSIVE"))),
    9: ("STUDY_REGISTRATION_INVALID", lambda c: study(c, registered_at=SEEN + timedelta(hours=1))),
    10: ("LABEL_EVIDENCE_INVALID", lambda c: ev(c, label_set_tenant_id="tenant-b")),
    11: ("RECORD_STATISTICS_INCONSISTENT", lambda c: replace(c, record=replace(c.record, false_accept_count=2))),
    12: ("RECORD_EXPIRED", lambda c: replace(c, now=VALID_UNTIL)),
}


def broken(mask):
    case = BASE
    for check in (12, 11, 10, 9, 8, 7, 6, 4, 3, 2, 1):
        if mask & (1 << (check - 1)):
            case = BREAKERS[check][1](case)
    case = replace(case, record=seal_record(case.record))
    if mask & (1 << 4):
        case = replace(case, record=replace(case.record, content_hash="9" * 64))
    return case


@pytest.mark.parametrize("check", sorted(BREAKERS))
def test_each_check_alone_blocks_validated(check):
    assert code(broken(1 << (check - 1))) is ReasonCode(BREAKERS[check][0])


def test_no_combination_reaches_validated_unless_every_check_passes():
    seen = set()
    for mask in range(1 << len(BREAKERS)):
        decision = run(broken(mask))
        if mask == 0:
            assert decision.validated is True
            continue
        first = min(check for check in BREAKERS if mask & (1 << (check - 1)))
        assert decision.validated is False, mask
        assert decision.reason_code is ReasonCode(BREAKERS[first][0]), (mask, decision.reason_code)
        seen.add(first)
    assert seen == set(BREAKERS)


def test_a_past_decision_keeps_its_record_proof():
    decision = run(BASE)
    successor = seal_record(replace(BASE.record, record_id="record-2", prior_record_id="record-1", record_type="REVOCATION", status="REVOKED"))
    superseded = rec(BASE, is_current_tip=False)
    assert code(superseded) is ReasonCode.RECORD_SUPERSEDED
    assert code(replace(BASE, record=successor)) is ReasonCode.RECORD_REVOKED
    assert (decision.record_id, decision.record_content_hash) == ("record-1", BASE.record.content_hash)
    assert successor.content_hash != BASE.record.content_hash


def test_every_stored_field_binds_the_record_hash():
    import dataclasses

    excluded = {"content_hash", "is_current_tip"}
    for field in dataclasses.fields(ValidationRecordView):
        if field.name in excluded:
            continue
        value = getattr(BASE.record, field.name)
        if isinstance(value, bool):
            changed = not value
        elif isinstance(value, int):
            changed = value + 1
        elif isinstance(value, float):
            changed = value + 0.25
        elif isinstance(value, datetime):
            changed = value + timedelta(seconds=1)
        elif isinstance(value, str):
            changed = value + "x"
        elif value is None:
            changed = "x"
        elif isinstance(value, tuple):
            changed = value + ("x",)
        else:
            changed = {"x": {}}
        other = replace(BASE.record, **{field.name: changed})
        assert record_content_hash(other) != record_content_hash(BASE.record), field.name
    assert record_content_hash(replace(BASE.record, is_current_tip=False)) == record_content_hash(BASE.record)


def test_the_answer_labels_follow_the_label_set():
    labels = dict(BASE.evidence.label_set.answer_labels)
    assert list(labels.values()).count(AnswerLabel.BAD) == 23
    assert BASE.record.real_bad_answer_count == 22
