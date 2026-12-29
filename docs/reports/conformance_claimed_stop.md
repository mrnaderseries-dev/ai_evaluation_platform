# Conformance: claimed stop codes in stored events

Date: 2026-12-29. No Git command, no real model call, no key read, no container touched. No point is BLOCKED.

## 1. Results

- **Valid claims are accepted:** a single `run_failed` with `stop_reason: AGENT_ERROR` and one of `CONTEXT_LIMIT`, `INVALID_STEPS`, `MODEL_UNAVAILABLE`, `TOOL_UNAVAILABLE` records no lifecycle issue and no contradiction.
- **Unsupported evidence is information:** valid claims add `lifecycle.claimed_stop_code` and `lifecycle.claimed_stop_supported`; the report also has a claimed-codes table in Markdown. For `MODEL_UNAVAILABLE` and `TOOL_UNAVAILABLE` the checker uses `agent_stop` on the same stored events, so both agree. Missing support leaves the claim accepted and does not add an error or contradiction. A claim is not evidence: `MODEL_UNAVAILABLE` without support and `CONTEXT_LIMIT` without events still add `UNEXPLAINED_FAILURE`; a supported claim has an error or failed-tool event and does not.
- **Test correction:** before implementation, 4 tests failed. I corrected previously wrong expectations in `test_valid_claimed_stop_code_is_accepted` (`CONTEXT_LIMIT` and `INVALID_STEPS` without evidence) and renamed/corrected `test_unsupported_claim_is_information_not_a_failure` to `test_claim_without_evidence_stays_unexplained_failure`.
- **Invalid claims are refused:** unknown codes add `INVALID_CLAIMED_STOP_CODE`; a code on `run_completed` adds `CLAIMED_STOP_CODE_ON_RUN_COMPLETED`; a code with another stop reason adds `CLAIMED_STOP_CODE_WITH_OTHER_STOP_REASON`. Each is a `RUN_CONTRADICTORY` gap.
- **Old files are unchanged:** all 28 existing fixtures produced byte-identical JSON and Markdown reports before and after the change. The new lifecycle keys appear only when a valid code is present.
- The agreement test covers supported, no error event, a later model output, a tool that succeeds later, a failure without a call, and model/tool supported cases.

## 2. Checks

| Check | Result | Label |
|---|---|---|
| Corrected tests before implementation | 4 failed | TESTED AND FAILED, as required |
| `tests/conformance` after final change | 209 passed | TESTED AND PASSED |
| Existing fixture report hashes before vs after | 28/28 unchanged | TESTED AND PASSED |
| `ruff check --isolated` on new test file | all checks passed | TESTED AND PASSED |
| `ruff check --isolated` on checker files | 6 pre-existing style findings (import order, SIM114 on existing blocks); none added by this change | TESTED AND FAILED on existing lint debt |
| Other test folders, packaging check, full run | not run | NOT TESTED |

## 3. Changed files

| File | Why |
|---|---|
| `tools/conformance/checks.py` | Accept, refuse and report claimed stop codes; use `agent_stop` for support; keep `UNEXPLAINED_FAILURE` when no error or failed-tool event exists |
| `tools/conformance/report.py` | Conditional Markdown claimed-codes table, emitted only when a run has a valid claimed code |
| `tests/conformance/test_claimed_stop_conformance.py`, new | Acceptance, refusal, support agreement and baseline-invariance expectations |
| `docs/reports/conformance_claimed_stop.md` | This report |
