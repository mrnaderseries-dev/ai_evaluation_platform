# Case classification

A dataset author can label each case with its risk and verifiability. The labels are static: they are written with the dataset, never predicted, and never derived from evaluator output. The design is in `docs/reports/R10_phase2b_plan.md` (sections 3.1, 3.2 and 11).

## Format

The labels live in the reserved `case_classification` object of `EvaluationCase.metadata_json`:

```json
{
  "case_classification": {
    "risk": "HIGH",
    "reference_available": true,
    "derivable": false,
    "review_requirement": "GENERAL"
  }
}
```

| Field | Values |
|---|---|
| `risk` | `LOW`, `MEDIUM`, `HIGH` (exact, upper case) |
| `reference_available` | JSON boolean |
| `derivable` | JSON boolean |
| `review_requirement` | `NONE`, `GENERAL`, `EXPERT` (exact, upper case) |

## Rules

- **Absent key:** the case is **unclassified** and keeps today's behaviour. Its content hash does not change.
- **Present key:** the value must be an object with exactly these four fields. All of the following are rejected when the dataset version is finalized, with an error that names the case and the field but not the value:
  - `null`;
  - a partial object;
  - an unknown field;
  - a string or integer where a boolean is required;
  - a value in the wrong case or outside the vocabulary.
- **Effective review:** `HIGH` risk always requires review. `HIGH` with `review_requirement: NONE` is treated as `GENERAL`. For `LOW` and `MEDIUM`, a declared `GENERAL` or `EXPERT` is honoured.
- **Verification:** verification is possible when `reference_available` or `derivable` is true.
- **Hashing:** the object is part of `metadata_json`, so it is part of the canonical dataset content hash. Changing a label on a finalized version is refused, and an out-of-band change is detected by `verify_finalized`. To change a label, create a new dataset version.

## Isolation

- `ai_eval_platform.cases.classification` imports only the standard library. It accepts only the static metadata mapping, and no model, judge or evaluator classifies a case.
- No module under `ai_eval_platform.evaluation` imports `ai_eval_platform.cases` or names the `case_classification` key.
- Evaluators receive only `EvaluationCriteria`, built from the reserved `evaluation_criteria` object. The agent under evaluation receives only the question and its version identity.

These rules are enforced by `tests/cases/test_case_classification.py` and `tests/cases/test_case_classification_isolation.py`.

## What uses the labels

Nothing in the release decision uses the labels yet. The pure case-outcome function in `ai_eval_platform.cases.outcomes` accepts a parsed classification. It has no caller and no persistence until a later slice wires it under decision semantics `4.0.0`.
