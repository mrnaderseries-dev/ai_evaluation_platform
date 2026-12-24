# R10 Phase 2b slice 7: claim support judge version 4 (prompt only)

Date: 2026-12-23. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/2b_slice7/` holds the originals and `NEW_FILES.txt`.
- **Off limits:** `r10-pilot-key`, `items_eval.jsonl` and `labels_eval.jsonl` were not opened. No data file was read for this slice.
- **No model:** no real model was called.

## Result

| Item | Label |
|---|---|
| 1. Exceptions and conditions rule (excepted case allowed; "never allowed" contradicted by one allowed case; "allowed in some case" supported by one case, even with conditions) | TESTED AND PASSED (failing first) |
| 2. Scope words read exactly; "all cases" needs all cases, "at least one case" needs one | TESTED AND PASSED (failing first) |
| 3. Closed lists: an unlisted kind or form is contradicted | TESTED AND PASSED (failing first) |
| 4. Before the verdict, the reason names any exception, condition or limit that decides the claim | TESTED AND PASSED (failing first) |
| No example from any data file | TESTED AND PASSED: template has no number other than 600 and none of the fixture texts (existing test). The rules were written in general words, without reading any data file |
| Version 3 kept: fields, parsing, limits, defaults, output schema `claim_support_verdicts/2`, truncation policy | TESTED AND PASSED |
| New implementation version `claim_support/4`, new prompt hash | TESTED AND PASSED |
| Groundedness unchanged (SHA-256 of its three files; pin tests) | TESTED AND PASSED |
| Focused suites (`tests/evaluation`, `tests/pilot`, `tests/validation`, case isolation) | TESTED AND PASSED: `1034 passed` |
| Ruff (CI gate F821; F401/F821/F841 on changed files); LF endings kept | TESTED AND PASSED |
| Full suite without `DATABASE_URL`, after the final change | TESTED AND PASSED: `3706 passed, 106 skipped in 743.20s` |
| `import_check` | TESTED AND PASSED: 276 of 276, `RESULT: OK` |
| Whether version 4 judges better on a real model | NOT TESTED; it needs a new run on the tuning set |

## Changes

- **Engine:**
  - `IMPLEMENTATION_VERSION = "claim_support/4"`.
  - The prompt gains three headed blocks after the version 3 rules: "Exceptions and conditions", "Scope" and "Closed lists". The exact sentences are pinned in `test_version_four_states_the_rules_for_exceptions_scope_and_closed_lists`.
  - The reason rule follows these blocks.
  - Nothing else changed.
- **Prompt hash:** `cf7df31f…3399` (version 3) became `bd0c03ce1a9b9c938745e786fbdd3d7303b0543ee8bed6ee30c1e7a7cf353536`.
- **Docs:** `docs/evaluation/claim_support_judge.md` has a version 4 section, the version table and the test count (160).
- **Runner:** unchanged; its `tool_version` stays `pilot_run_claim_support/3`, because its output format did not change.

## Existing test expectation changed

- `test_the_manifest_declares_its_own_identity`: `"claim_support/3"` became `"claim_support/4"`. This assertion hardcodes the latest version.

## Tests

- **New tests:** 3, in `tests/evaluation/test_claim_support_judge.py`:
  - the four new rules, as exact phrases;
  - the version 3 rules and reply shape kept, with the reason rule before the data block;
  - only the prompt changed: the hash differs from version 3, and the output schema, truncation policy, limits and defaults are equal to version 3.
- **Failing first:** `4 failed, 156 passed`. After the implementation: `160 passed`.
- **Planted bug:** removing the reason rule failed 2 tests; the file was restored byte-identical.

## Part 1: freeze judge version 3 (added on request)

**Why:** on the ContractNLI tuning set, version 4 did not beat version 3 (20 of 30 against 22 of 30). Version 3 is the judge.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/2b_slice7_part1/` holds the originals and `NEW_FILES.txt`.
- **Off limits:** no off-limits file was opened, and no model was called.

| Item | Label |
|---|---|
| `ClaimSupportJudge(prompt_version=3 \| 4)`, default 3; other values (`2`, `5`, `"3"`, `3.0`, `True`, `None`) raise `ValueError` | TESTED AND PASSED (failing first: 17 failed in the judge tests) |
| Version 3 uses the version 3 template exactly as it was: the template block was copied verbatim from `/mnt/c/Users/user/R10_2c_snapshots/2b_slice7/` | TESTED AND PASSED: prompt hash `cf7df31f…3399` reproduced |
| Pinned frozen manifest: `prompt_version=3`, model `gemini-3.5-flash-lite` @ `generativelanguage.googleapis.com`, `max_tokens_base=2048`, `max_tokens_limit=10240`, `max_context_chars=24000`, other settings default → `prompt_template_hash cf7df31f7f544ce3649a7de16683c6df42f528ead9660716f931dc241cbf3399`, `manifest_hash 6a1abb6e4c0ac828bfb3f9c9919ba688788bcf20067bec5abe74c69b0439374e` | TESTED AND PASSED: reproduced exactly with the explicit and with the default `prompt_version`. Before any change, the snapshot module gave the same two values (feasibility check, no conflict) |
| Runner `--prompt-version 3\|4` (default the engine default 3); another value is refused before any model call; `--resume` refuses a different version | TESTED AND PASSED (failing first: 5 failed) |
| No other behaviour change: parsing, limits, defaults, output schema and manifest fields identical for both versions; `prompt_version` is not a manifest field; groundedness files unchanged (SHA-256) | TESTED AND PASSED |
| Focused (`tests/evaluation`, `tests/pilot`, `tests/validation`, case isolation) | TESTED AND PASSED: `1248 passed` |
| Ruff, LF endings, no comments | TESTED AND PASSED |
| Full suite at the end, without `DATABASE_URL` | TESTED AND FAILED: `1 failed, 3919 passed, 106 skipped in 1343.59s`; the one failure is the accepted benchmark flake `tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded`, threshold unchanged; rerun alone after the final change: `4 passed in 8.18s` |
| `import_check` | TESTED AND PASSED: 282 of 282, `RESULT: OK` |

**Changes:**
- **Engine:**
  - `IMPLEMENTATION_VERSION = "claim_support/3"` and `PROMPT_TEMPLATE_HASH` describe the default.
  - `CLAIM_SUPPORT_PROMPT_TEMPLATE` (alias `_V3`) is the verbatim version 3 template.
  - New: `CLAIM_SUPPORT_PROMPT_TEMPLATE_V4`, `PROMPT_TEMPLATE_HASH_V4`, `IMPLEMENTATION_VERSION_V4 = "claim_support/4"`, `PROMPT_VERSIONS = (3, 4)`, `DEFAULT_PROMPT_VERSION = 3` and a `prompt_version` property.
  - The constants are read at call time, so the existing "manifest changes when a constant changes" test still bites.
- **Runner:** `--prompt-version`; the settings error message names it. `tool_version` stays `pilot_run_claim_support/3`, because the output format did not change.
- **Docs:** `docs/evaluation/claim_support_judge.md` states that version 3 is frozen and gives the pins; `pilot_tools.md` documents the flag.

**Existing test expectations changed (all required by "the default becomes 3"):**
- `test_the_manifest_declares_its_own_identity`: `"claim_support/4"` became `"claim_support/3"`. It hardcodes the default version.
- The three slice 7 tests (`test_version_four_states_the_rules…`, `…keeps_the_version_three_rules…`, `…changes_only_the_prompt`) now read `CLAIM_SUPPORT_PROMPT_TEMPLATE_V4` and `PROMPT_TEMPLATE_HASH_V4` instead of the default-named constants. Their assertions are unchanged.

**New tests:**
- **Judge:** 13 new judge tests:
  - version 3 is the default;
  - the frozen manifest pins;
  - version 4 is selectable with its own identity, and its prompt is what gets sent;
  - version 3 sends the version 3 prompt;
  - unknown versions are refused (6 cases);
  - version 4 is version 3 plus exactly the 10 added lines;
  - both versions parse a reply identically;
  - neither template contains an example.
- **Runner:** 5 new runner tests.

**Planted bugs, each caught and each file restored byte-identical:**
- default version 4 (9 failed);
- version 3 sends the version 4 template (2);
- loose `prompt_version` typing (1);
- the runner not passing the version (4).

Work stopped here, as instructed.
