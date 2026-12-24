# Claim support evaluator (`claim_support`)

`ai_eval_platform.evaluation.evaluators.claim_support.ClaimSupportEvaluator` measures whether the context supports each claim of an agent answer:
1. it splits the answer into sentence claims with the deterministic extractor `ai_eval_platform.evaluation.claim_extraction`;
2. it asks the claim support judge (`docs/evaluation/claim_support_judge.md`) once for a verdict on every claim.

The plan is `docs/reports/R10_phase2b_wiring_plan.md`, as amended by its section 7 (W1 to W4).

## No measured judge rate applies to these claims (W2)

The judge was measured on short, single claims written for the ContractNLI and pilot sets. Sentence claims cut from a real agent answer are a different input: they are longer, they can hold several parts, and they include text that is not a claim. So no measured judge rate applies to the verdicts of this evaluator until the judge has been measured on such claims. Every result records `claim_source: "agent_answer_sentences"` so that this input kind stays visible.

The verdicts are evidence for case outcomes. They are not a score and not a pass verdict, and the judge is not validated (`judge_validated` is always `false`; see `docs/cases/case_evidence_mapping.md`).

## Extraction: `sentence-split/1`

- **Boundaries:** a line break is a boundary. A run of `.`, `!`, `?` or `…` is also a boundary, together with any closing quote or bracket, when whitespace or the end of the text follows. A decimal point such as `3.5` is therefore not a boundary.
- **Over-splitting:** an abbreviation followed by a space, such as `e.g. ` or `Mr. `, is split. This is a known over-split of rule version 1.
- **Whitespace:** whitespace inside a claim is collapsed to single spaces.
- **Text without a letter or digit:** text such as `...` or a bare bullet joins the previous claim, or the next claim when it comes first. No text is dropped.
- **Conservation:** every non-whitespace character of the answer belongs to exactly one claim, in order. If the claims do not cover the answer, the extraction is refused (`conservation_violated`).
- **Refusals:** extraction never truncates and never returns a partial list. It refuses in these cases:

  | Reason | When |
  |---|---|
  | `no_answer` | The answer is missing or blank. |
  | `no_claim_text` | The answer has no letter or digit. |
  | `too_many_claims` | There are more claims than the judge's `max_claims` (30). |
  | `claim_too_long` | A claim is longer than `max_claim_chars` (1000). |
- **Claim ids:** `c1`, `c2`, …, in answer order.
- **Non-claim text:** greetings and questions are kept as claims, because a deterministic rule cannot tell them apart. The judge then sees them as claims.

### Multi-part sentences (W3)

A multi-part sentence stays one claim, and the judge rule "every part must hold" applies to it.

Rule `clause-markers/1` marks a claim as having more than one clause when it contains:
- a semicolon;
- a colon that is not between two digits;
- one of these words: `and`, `but`, `or`, `nor`, `yet`, `so`, `because`, `although`, `though`, `while`, `whereas`, `unless`, `except`, `if`, `when`, `whenever`, `where`, `then`, `however`, `which`, `who`, `whom`, `whose`.

The rule over-counts on purpose; for example, "salt and pepper" counts as two clauses. Its purpose is to make possible merges visible, not to parse grammar. Each claim records `multi_clause`, and each result records `multi_clause_claims`.

## Judge version: pinned to 3 (W4)

The evaluator always builds `ClaimSupportJudge(model, prompt_version=3)`. It has no argument that selects another version. The version is recorded in two places:
- `decoding.prompt_version` of the manifest;
- `prompt_version` of every result payload.

## Manifest

The manifest schema (`evaluator-manifest/1`) is unchanged (decision 2). The evaluator manifest copies the judge manifest and changes three fields:

| Field | Value |
|---|---|
| `implementation_version` | `claim_support_evaluator/1\|judge=claim_support/3\|extractor=sentence-split/1\|clauses=clause-markers/1` |
| `output_schema_version` | `claim_support_result/1\|verdicts=claim_support_verdicts/2` |
| `decoding` | the judge decoding plus `prompt_version: 3` |

`metric_name`, `engine_kind` (`llm_judge`), model id, provider host, prompt template hash and preprocessing are those of the judge. A change to any of these inputs changes the manifest hash, and with it the evaluator set hash of a run that requests `claim_support`, so such a run is not reused:
- the evaluator, extractor, clause rule or result schema version;
- the pinned prompt version;
- any judge setting;
- the model or the host.

A plan that does not request `claim_support` keeps its evaluator set hash.

## Assembly

`production_evaluators(chat_model=...)` adds the evaluator only when a judge model is configured, next to `groundedness`. Without a model, the metric is absent, and a plan that requires it is refused before any agent call ("requires a judge engine"). It is never one of the `default_evaluators()`.

The metric semantics are:
- `is_score=False`, scale `unbounded`, no bounds;
- no score threshold can gate it.

Policy, release, API and deployment code is unchanged. Decision semantics 2.0.0 and 3.0.0 read a non-score metric only on its success status, as for `latency`.

## Result payload

The row has `passed=None`, `score=None` and `value=None`, so the run summary counts it as `no_verdict`. `EvaluationResult.metrics` holds `status`, `value` and, for a failure, `failure_kind`. Everything else is under the key `claim_support`:

| Key | Content |
|---|---|
| `result_schema_version` | `claim_support_result/1` |
| `prompt_version`, `judge_implementation_version` | `3`, `claim_support/3` |
| `claim_source` | `agent_answer_sentences` |
| `extractor` | `version`, `clause_rule_version`, `claim_count`, `multi_clause_claims`, `claims` (`claim_id`, `text`, `multi_clause`) |
| `context_state` | `PRESENT`, `ABSENT` or `TRUNCATED_UNKNOWN` |
| `truncation`, `max_tokens` | from the judge result |
| `judgments` | one record per claim, in claim order: `claim_id`, `verdict`, `reason`, `quote`, `quote_found`, `verdict_last` |

A successful raw reply is not stored (decision 4).

## Failures (fail closed, never a partial verdict list)

| Situation | Status | `failure_kind` | Payload |
|---|---|---|---|
| No answer or no question | `UNAVAILABLE` | `missing_input` | no model call |
| No context source or no context text | `UNAVAILABLE` | `unavailable_context` | `context_state: ABSENT`, no model call |
| Extraction refused | `ERROR` (`ClaimExtractionError`) | `missing_input`, or `invalid_output` for a conservation failure | `error: {stage: extraction, reason}`, no model call |
| Context only whitespace | `ERROR` | `unavailable_context` | `context_state: ABSENT` |
| Unreadable or incomplete reply | `ERROR` (`ClaimSupportJudgeError`) | `invalid_output` | `error: {stage: judge}`, `raw_judge_reply` capped at 512 characters |
| Provider failure | `ERROR` | the exception's `failure_kind` | `error: {stage: judge}` |

No failure carries `judgments`.

## Tests

All tests use fake models and invented fixtures:

| File | Tests | Covers |
|---|---|---|
| `tests/evaluation/test_claim_extraction.py` | 47 | the extractor |
| `tests/evaluation/test_claim_support_evaluator.py` | 32 | the evaluator, registration and manifest identity |
| `tests/evaluation/test_claim_support_assembly.py` | 10 | assembly, run identity and reuse, and result mapping |
