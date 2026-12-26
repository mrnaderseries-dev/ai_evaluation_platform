from .canonical import OrderIndex, make_report
from .models import (
    ReportStatus,
    RULE_IDS,
    RULE_VERSION,
    RuleConfig,
    RuleReport,
    RunInput,
    RunReport,
)
from .rules import RULES, RuleFn, base_thresholds


def evaluate_rule(
    rule_id: str,
    run: RunInput,
    *,
    config: RuleConfig | None = None,
    rules: dict[str, RuleFn] | None = None,
    order: OrderIndex | None = None,
) -> RuleReport:
    effective_config = config or RuleConfig()
    registry = RULES if rules is None else rules
    try:
        if registry is RULES:
            index = order if order is not None else OrderIndex.from_steps(run.steps)
            return registry[rule_id](run, effective_config, index)
        return registry[rule_id](run, effective_config)
    except Exception as exc:
        return make_report(
            rule_id,
            ReportStatus.FAILED,
            base_thresholds(rule_id, effective_config),
            run.visibility,
            details={"error_type": type(exc).__name__},
        )


def evaluate_run(
    run: RunInput,
    *,
    config: RuleConfig | None = None,
    rules: dict[str, RuleFn] | None = None,
) -> RunReport:
    effective_config = config or RuleConfig()
    registry = RULES if rules is None else rules
    index = OrderIndex.from_steps(run.steps) if registry is RULES else None
    reports = tuple(
        evaluate_rule(
            rule_id,
            run,
            config=effective_config,
            rules=registry,
            order=index,
        )
        for rule_id in RULE_IDS
    )
    return RunReport(
        run_id=run.run_id,
        rule_versions={rule_id: RULE_VERSION for rule_id in RULE_IDS},
        reports=reports,
    )
