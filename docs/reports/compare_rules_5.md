# Comparison Command Under Decision Rules 5.0.0

## Results

| Check | Result | Label |
|---|---|---|
| Before run: compare all `.py` and `.sql` files in `C:\Users\user\aep-shop\src\ai_eval_platform` and `C:\Users\user\ai-evaluation-platform\src\ai_eval_platform`, ignoring line endings | `count_a=369 count_b=369 differing=0` | TESTED AND PASSED |
| Failing test first: `pytest tests/tools/test_compare_shop_versions.py::test_the_fault_proxy_forwards_instructions_without_calling_the_fault_or_counting_a_request` on the old `FaultProxy` | `1 failed in 3.95s`; `assert 501 == 404` (`Unsupported method ('GET')`) | TESTED AND FAILED |
| Same test after adding `GET` forwarding to `FaultProxy` | `1 passed in 5.26s` | TESTED AND PASSED |
| After run: compare the same folders again | `count_a=369 count_b=369 differing=0` | TESTED AND PASSED |
| Only full test file, one process: `pytest tests/tools/test_compare_shop_versions_full.py -q --tb=short -rs` with `SHOP_AGENT_TEST_PYTHON=C:\Users\user\aep-shop\examples\shop_agent\.venv\Scripts\python.exe` and `PYTHONPATH=C:\Users\user\aep-shop\src;C:\Users\user\aep-shop` | `7 passed in 371.03s (0:06:11)` | TESTED AND PASSED |

The planted missing-event test produced `INCONCLUSIVE` (rule `run_evidence_incomplete`, semantics `5.0.0`); the expected value was not changed. The installation was not changed. No containers, real model calls, key reads, Git commands, or writes to `C:\Users\user\ai-evaluation-platform` were made.

## Changed Files

- `tools/full_run/faults.py`
  - Added `GET` forwarding in `FaultProxy`: forwards the same path to the target server, returns its status and body, does not call the fault, and does not count as a request.
- `tools/full_run/compare.py`
  - Removed the unused `decision.get("rules_version")` fallback.
- `tests/tools/test_compare_shop_versions.py`
  - Contains the fast `GET` forwarding test that failed before the fix and passed after it.
- `tests/tools/test_compare_shop_versions_full.py`
  - `test_a_planted_missing_event_is_not_allowed` now compares `BACKWARD`, which ends in `ALLOWED` without the fault.
- `docs/reports/compare_rules_5.md`
  - This report with the real results.
