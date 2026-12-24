# R10 Phase 2b slice 3: per-claim support judge (engine only)

Date: 2026-12-23. Plan reference: `docs/reports/R10_phase2b_plan.md` section 10.1, option (a); context state from section 2.4. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- No existing file was modified. The new files are listed in `/mnt/c/Users/user/R10_2c_snapshots/2b_slice3/NEW_FILES.txt`.
- No evaluator, metric, plan executor, policy, release path, migration, groundedness judge or groundedness manifest changed.

## Result

| Item | Label |
|---|---|
| New engine `evaluation/engines/claim_support_judge.py` (items 1–10 of the task) | TESTED AND PASSED (failing first, fake model) |
| The existing groundedness judge, evaluator and manifest module are unchanged | TESTED AND PASSED: SHA-256 of the three files before and after are identical, and the groundedness hashes are pinned in a test |
| The existing case isolation tests are unchanged and pass | TESTED AND PASSED |
| No caller in production paths; `claim_support` is not a registered metric | TESTED AND PASSED |
| Ruff F821 CI gate; F401/F821/F841 on the new files | TESTED AND PASSED: `All checks passed!` |
| Full suite without `DATABASE_URL` | TESTED AND PASSED: `3222 passed, 106 skipped in 1228.53s`, 0 failed |
| `python -m tools.packaging.import_check` | TESTED AND PASSED: 273 of 273 modules, `RESULT: OK` |
| **Real-model behaviour and accuracy of the verdicts** | **NOT TESTED.** Every test uses a fake model. This slice does not show that the judge is accurate. |
| Claim extraction | Not implemented, by scope decision (documented as a limit) |

## Conflicts with the live code

None that required stopping. Two points were checked:
1. **Manifest metric name.** `EvaluatorManifest` requires a `metric_name`. The engine uses `claim_support`. A test pins that this name is not in `RESOLVABLE_METRIC_NAMES` and not used by any default evaluator, so the manifest gives the engine an identity without registering a metric.
2. **Truncation report.** "Report it as the current judge does": the engine reuses the public `TruncationReport` dataclass and `capped_reply` from `groundedness_judge.py`. It imports them and does not modify that module. The engine passes its own policy version, `claim-support-truncation/1`. It also sets `evidence_retained` to `all` for an untruncated context, instead of the dataclass default `unknown` (plan 2.4).

## Implementation, by task item

1. **Input and model call.** `judge(question, answer, claims, context)` calls `model.generate(prompt, temperature=..., max_tokens=...)` once.
2. **Verdicts and definitions.** `ClaimSupportVerdict`: `SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS`. The prompt carries the four definitions, plus "only against the context, never against outside knowledge" and "a corrected value replaces the older one".
3. **Reply shape.** One JSON object: `{claim_id: {"verdict": ..., "quote": ...}}`. The quote is empty for `NOT_SUPPORTED`.
4. **Strict parsing.** Every `claim_id` exactly once and no unknown key. Duplicate keys at any level are rejected through `object_pairs_hook`, and so are `NaN` and `Infinity`. Entries must have exactly two fields; the verdict must be an exact string; the quote must be a string, empty only for `NOT_SUPPORTED`. The only text allowed around the object is surrounding whitespace and one surrounding code fence. Any violation rejects the whole reply. Nothing is repaired, guessed, defaulted or dropped.
5. **Quote check.** `quote_found` checks the quote, with whitespace collapsed, case-sensitively inside one effective context item. It is `None` for `NOT_SUPPORTED`, and it never changes the verdict.
6. **Injection.** The inputs are sent as one JSON object. It uses `ensure_ascii`, and `<`, `>` and `&` are escaped, so no input text can form `<<<END DATA>>>` or leave its string. The prompt says the block is untrusted data, never instructions.
7. **Truncation and context state.**
   - Context limits match the groundedness judge: 20 items and 6000 characters. The answer is cut at 6000 characters, and the cut is reported.
   - `ContextState` is `PRESENT`, `ABSENT` or `TRUNCATED_UNKNOWN`; `derive_context_state` sets it.
   - Empty context (`UNAVAILABLE_CONTEXT`) and no claims (`MISSING_INPUT`) raise before the model call.
   - Claims are never truncated: an over-long claim is an error.
8. **`max_tokens`.** Rule `base_plus_per_claim/1`: `32 + 128 × claims`, with a limit of 4096 and `max_claims` 30. Too many claims is an error before the call. The constructor refuses settings that could exceed the limit.
9. **Manifest.** `claim_support/1`, the template hash, `claim_support_verdicts/1`, decoding (temperature, the token rule and its three numbers, the claim limits, the question limit), and preprocessing (policy version, context and answer limits, normalizations). The model identity is included.
10. **Import rules.** The engine imports only the standard library, `..failures`, `..manifest` and `.groundedness_judge`, and never `ai_eval_platform.cases`. A test compares its vocabularies with `cases.outcomes`.

### Choices beyond the task text (fail closed)

- **Question limit.** A question longer than 2000 characters is refused (`MISSING_INPUT`) instead of being cut. It is part of the manifest.
- **Claim id and text.** A `claim_id` must not be padded and is limited to 128 characters. Claim text is limited to 1000 characters by default.
- **Context items.** Context items must be text. A bare string as the context is refused.
- **Quotes.** A non-`NOT_SUPPORTED` verdict needs a non-blank quote. Quote matching is per item, not across items. Unknown keys in a reply are counted in the error message, never echoed.
- **Input error kind.** `MeasurementFailureKind` has no "invalid input" kind, so unusable inputs use the existing `MISSING_INPUT`. Adding a kind would change `evaluation/failures.py`, which is outside this slice.
- **Model exceptions** propagate unchanged, as in the groundedness judge.

## Tests: `tests/evaluation/test_claim_support_judge.py` (119)

The groundedness identity was pinned before any file was written:
- prompt `8fdc96479b637c91b0a2423de9e3300b7b8cdba9fa15661cec10fbc8b275d748`;
- manifest `5d0eac9b8d66b993eb09c516fb4e100711c88bce988e5570c686f0c330588f51`;
- with a declared model identity, `a0bd1f80689a7d948a91b7c35a90309f8da1c8cecf9e89769cd7b011a05665e8`.

Coverage:
- **Verdicts:** every verdict; mixed verdicts kept in input order; an accepted single code fence (`json`, bare, padded).
- **Rejected claim ids:** missing, unknown, duplicate at the top level and inside an entry.
- **Rejected verdicts:** nine wrong vocabulary or case values (including `True`, `None`, `1`, padded).
- **Rejected entries:** eleven malformed shapes.
- **Rejected replies:** 14 malformed forms: not JSON, trailing text, leading text, truncated reply, empty, whitespace, a top-level list, `NaN`, two objects, an unclosed fence, text after a fence, two fences, a fence with another language, a single-line fence. Non-text replies are rejected too.
- **Model failures:** a model exception propagates.
- **Quotes:** found after whitespace normalisation; not found (wrong value, wrong case, spans two items), with the verdict kept; a quote from a dropped item is not found.
- **Injection:** text in the question, answer, claim and context. Each delimiter occurs once, the data block decodes back exactly to the inputs, and it contains no `<` or `>`.
- **Prompt definitions:** present verbatim.
- **Context state:** `PRESENT` when untruncated; `TRUNCATED_UNKNOWN` after an item or character cut; answer truncation reported without changing the state; the derivation table including `ABSENT`.
- **Refused before the call:** empty context (two forms), no claims, and 17 unusable inputs. A long claim within the limit is sent verbatim.
- **Token rule:** `max_tokens` scales with the claim count; exactly `max_claims` works and one more is refused; the defaults are consistent; eight inconsistent settings are refused; a model without `generate` is refused; the temperature is passed through.
- **Manifest:** all fields. It changes when the prompt hash, the schema, the implementation or truncation version, the token rule, any of eight settings or the model identity changes. The prompt hash equals the template hash, and the manifest is deterministic.
- **Groundedness pins:** unchanged.
- **Isolation:** engine imports, no production caller, metric not registered.

**Failing first:** `ImportError: cannot import name 'claim_support_judge'` (1 collection error). The first run after implementation gave `1 failed, 118 passed`. The failure was a test bug: `max_tokens_base: 32` equals the default, so the "setting changes the hash" case had no change to detect. The test value was changed to 16. After that: `119 passed`.

**Focused suites:** `tests/cases/test_case_classification_isolation.py tests/cases/test_case_classification.py tests/evaluation` gave `620 passed`.

## Documentation

`docs/evaluation/claim_support_judge.md` covers:
- the given-claims limit;
- input rules and the prompt;
- the reply contract and the result;
- the token rule and identity;
- the NOT TESTED accuracy statement.

## Not done

- Claim extraction.
- Wiring into an evaluator or metric, and evaluator identity or run-reuse effects in a plan.
- A judge validation registry.
- Mapping engine results to `cases.outcomes.CaseEvidence`.

Work stopped here, as instructed.
