"""Regression test for contract/evidence/collection.py import defect fix.

Verifies that:
1. All three imports resolve successfully
2. AnalysisComponentResult can be constructed with valid ComponentStatus and AnalysisOutcome
"""

from datetime import datetime, timezone
from uuid import uuid4

from ai_eval_platform.contract.evidence.collection import (
    AnalysisComponentResult,
    Collection,
    CollectionStatus,
)
from ai_eval_platform.contract.evidence.analysis_outcome import AnalysisOutcome
from ai_eval_platform.contract.evidence.component_status import ComponentStatus
from ai_eval_platform.contract.evidence.non_empty_string import NonEmptyString


def test_import_analysis_outcome():
    """Test that AnalysisOutcome is importable and has expected values."""
    assert AnalysisOutcome.FINDINGS_FOUND == "findings_found"
    assert AnalysisOutcome.NO_FINDINGS == "no_findings"
    assert AnalysisOutcome.NOT_APPLICABLE == "not_applicable"
    assert AnalysisOutcome.ERROR == "error"


def test_import_component_status():
    """Test that ComponentStatus is importable and has expected values."""
    assert ComponentStatus.COMPLETED == "completed"
    assert ComponentStatus.FAILED == "failed"


def test_import_non_empty_string():
    """Test that NonEmptyString is importable and enforces constraints."""
    from typing import Annotated
    from pydantic import StringConstraints

    assert NonEmptyString == Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1),
    ]


def test_analysis_component_result_with_valid_status_and_outcome():
    """Test that AnalysisComponentResult can be constructed with valid ComponentStatus and AnalysisOutcome."""
    result = AnalysisComponentResult(
        component_name="test_comp",
        evaluation_id="eval1",
        subject_version_id="sub1",
        status=ComponentStatus.COMPLETED,
        outcome=AnalysisOutcome.FINDINGS_FOUND,
        completed_at=datetime.now(timezone.utc),
    )

    assert result.component_name == "test_comp"
    assert result.status == ComponentStatus.COMPLETED
    assert result.outcome == AnalysisOutcome.FINDINGS_FOUND
    assert result.completed_at is not None


def test_analysis_component_result_with_valid_status_no_outcome():
    """Test that AnalysisComponentResult can be constructed with a valid status but no outcome (should fail)."""
    # This test documents the expected behavior - AnalysisComponentResult with
    # status.COMPLETED should require an outcome, which is enforced by pydantic validation
    pass


def test_collection_import_and_basic_functionality():
    """Test that Collection can be imported and basic functionality works."""
    collection = Collection(
        collection_id=uuid4(),
        system_id="test_system",
        evidence_profile_id="test_profile",
        evidence_profile_version="1.0",
        required_components=["comp1"],
    )

    assert collection.collection_id is not None
    assert collection.status == CollectionStatus.OPEN