import pytest

from ai_eval_platform.monitoring.behavior import (
    ReportStatus,
    RULE_IDS,
    SCENARIOS,
    evaluate_rule,
    run_fixture,
)

EXPECTED = {
    "planted": ReportStatus.SIGNAL,
    "healthy": ReportStatus.NO_FINDING,
    "near_miss": ReportStatus.NO_FINDING,
}


@pytest.mark.parametrize("rule_id", RULE_IDS)
@pytest.mark.parametrize("kind", ("planted", "healthy", "near_miss"))
def test_packaged_fixtures(rule_id, kind):
    assert set(SCENARIOS[rule_id]) == set(EXPECTED)
    run = run_fixture(rule_id, kind)
    report = evaluate_rule(rule_id, run)
    assert report.status == EXPECTED[kind]
    assert report.signal_count == len(report.signals)


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_fixture_shuffle_invariance(rule_id):
    run = run_fixture(rule_id, "planted")
    baseline = evaluate_rule(rule_id, run)
    shuffled = run.model_copy(update={"steps": tuple(reversed(run.steps))})
    assert evaluate_rule(rule_id, shuffled) == baseline
