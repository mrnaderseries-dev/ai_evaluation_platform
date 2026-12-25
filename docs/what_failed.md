# What failed

Four things did not work as expected. For each: what we expected, what we measured (or, for one, only reviewed), and what changed. Every claim cites a file in this repository.

## 1. The LLM judge

- **Expected.** Before R10, judge scores were trusted as release evidence without proof that the judge is right ([`reports/R10_writeup.md`](reports/R10_writeup.md), section 1). The registry's bar for trust is a false-accept rate within 0.05 / 0.10 / 0.15 for HIGH / MEDIUM / LOW risk and a false-reject rate within 0.15, at 95% confidence (same file, section 4).
- **Measured.** The frozen claim-support judge (prompt v3 on `gemini-3.5-flash-lite`), run by the owner outside the repository (same file, section 6):
  - ContractNLI, 150 items: 26 of 100 bad claims accepted (Wilson 95% 0.184–0.354), 16 of 50 good claims rejected (0.208–0.458), 92 of 150 exact agreement. Breach at every limit.
  - ConditionalQA, 21 items: 1 of 14 bad accepted (0.013–0.315), 0 of 7 good rejected (0–0.354). Undecided at this size.
- **What changed.** Under 4.0.0 a judge counts only with a current VALIDATED record in the judge validation registry. External label sets such as ContractNLI are refused by the registry, so this judge has no record and resolves `RECORD_MISSING` ([`evaluation/judge_validation_registry.md`](evaluation/judge_validation_registry.md), "External labelled sets"; [`reports/R10_writeup.md`](reports/R10_writeup.md), sections 4 and 6). A judge can only become VALIDATED through a confirmatory study with our own human labels (same file, section 9).

## 2. Groundedness loosening decisions under 2.0.0

- **Expected.** Having groundedness judge results should never make a decision more permissive than not having them ([`reports/R10_semantics_4_slice1.md`](reports/R10_semantics_4_slice1.md), section 6.1, "Property").
- **Measured.** In a grid of 72 engine-level scenarios, the property was false in 11. In each of those, the decision is ALLOWED with the groundedness rows and INCONCLUSIVE without them. This happens under 2.0.0 and under 3.0.0 when groundedness is not gated. Adding the judge to a plan never loosened a decision; only gating it under 3.0.0 stopped it (same section). The counterexamples are strict xfails in [`../tests/policy/test_unvalidated_judge_cannot_loosen.py`](../tests/policy/test_unvalidated_judge_cannot_loosen.py) ([`reports/R10_writeup.md`](reports/R10_writeup.md), section 7).
- **What changed.** Decisions now carry `unvalidated_judge_metrics`, which labels groundedness `not_validated` / `no_validation_record`. No outcome, rule or policy hash changed, so the loosening itself still exists under 2.0.0 and ungated 3.0.0; it is now visible on the decision. 4.0.0 refuses to gate an `llm_judge` metric ([`reports/R10_writeup.md`](reports/R10_writeup.md), section 7; [`reports/R10_unvalidated_judge_api_fix.md`](reports/R10_unvalidated_judge_api_fix.md)). Demo scenario H shows the label ([`reports/R10_demo.md`](reports/R10_demo.md)).

## 3. Relationship analysis reporting coincidence

This was **reviewed, not measured**. No experiment ran relationship analysis on real data.

- **Expected.** A reported relationship should mean that one event follows another more often than chance would produce ([`analysis_remediation_design.md`](analysis_remediation_design.md), section 4.11, B).
- **Reviewed.** The code review found heuristics with no comparison against chance ([`analysis_remediation_design.md`](analysis_remediation_design.md), section 1 item 4 and section 2.4, findings REL-01 to REL-05):
  - any two records within 300 seconds in the same scope become a temporal relationship;
  - a signature seen in at least two runs becomes a repeated pattern;
  - three strictly increasing values become a cumulative trend;
  - nothing ever assigns `validated`. REL-05 also recorded no caller outside `analysis/`; today the only other caller is `RelationshipStage` in [`../src/ai_eval_platform/orchestration/stages.py`](../src/ai_eval_platform/orchestration/stages.py).
  The design gives worked arithmetic examples, not platform measurements: 200 records in one dense window give 19,900 candidate pairs, and 30 metric series of 3 points give 5 spurious "trends" on average (section 4.11, C).
- **What changed.** The analyzer code did not change: the 300-second window and the two-run rule are still in [`../src/ai_eval_platform/analysis/relationship_analyzer.py`](../src/ai_eval_platform/analysis/relationship_analyzer.py) (`max_temporal_gap_seconds`, `_find_repeated_patterns`). It stays out of the runtime path and does not feed release decisions; it runs only in the orchestrator stage graph and tests ([`../CLAUDE.md`](../CLAUDE.md), "Implemented and not wired"). The proposed fix (permutation null model, FDR control, replication, human review) is a target design only ([`analysis_remediation_design.md`](analysis_remediation_design.md), section 4.11, E).

## 4. The larger model that did not help

- **Expected.** No file in the repository records an expectation. The comparison asked whether the larger `gemini-3.5-flash` would agree with the tuning labels more often than `gemini-3.5-flash-lite`.
- **Measured.** On a 30-item tuning set: flash-lite with prompt v3 22 of 30, flash-lite with prompt v4 20 of 30, `gemini-3.5-flash` with prompt v3 19 of 30. The set is too small to rank the models ([`reports/R10_writeup.md`](reports/R10_writeup.md), section 6).
- **What changed.** The larger model did not score higher, so no change was made on its account. The frozen judge stays prompt v3 on `gemini-3.5-flash-lite` ([`evaluation/claim_support_judge.md`](evaluation/claim_support_judge.md), "Frozen pins"). That name is a mutable alias, so this judge can never reach VALIDATED (`MODEL_BINDING_UNPINNED`; [`reports/R10_writeup.md`](reports/R10_writeup.md), section 8).
