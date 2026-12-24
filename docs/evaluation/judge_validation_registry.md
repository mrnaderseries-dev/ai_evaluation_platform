# Judge validation registry: pure rules (Phase 3 slices 1 to 3)

The package `src/ai_eval_platform/validation/` holds the pure rules of the evaluator validation registry designed in `docs/reports/R10_phase3_plan.md` (sections 3, 5, 6, 7, 13, 14).
- **Pure:** there is no database, migration, file, environment, network or clock access.
- **One caller:** the decision semantics 4.0.0 release evidence step (`release/case_outcome_evidence.py`) resolves judges through `storage.validation_registry.JudgeValidationRegistry`. No other runtime layer imports the package or the registry. A test checks both.
- **Persisted:** migration `0022` and `storage/validation_registry.py` hold the registry (Registry storage below).
- **Decisions:** only decision semantics 4.0.0 reads the registry, through case outcomes; 2.0.0 and 3.0.0 decisions are unchanged.

| Module | Content |
|---|---|
| `canonical.py` | Canonical JSON and SHA-256. The rule is the same as `evaluation/manifest.py`, and a test pins the parity. |
| `judge_outcomes.py`, `rates.py` | Slice 1: answer outcomes, the GOOD/BAD/EXCLUDED_UNCLEAR roll-up, counts, the Wilson PASS/BREACH/UNDECIDED rule and minimum denominators. |
| `item_set.py` | Slice 2: validation items, the item set hash, answer origin, the risk assignment and its hash. |
| `labels.py` | Slice 2: claim-level human labels, agreement, kappa and the answer roll-up. |
| `strata.py` | Per-risk-level counts from labels plus judge receipts, including bad-answer origins. |
| `derivation.py` | Slice 3: the pure `judge_validated` derivation. |
| `external.py` | External human-labelled sets (ContractNLI, ConditionalQA): PILOT or INCONCLUSIVE, never VALIDATED. |

## Item set (`validation-item-set/1`)

**Item fields:**
- A validation item is question + source document + answer + claims (E6). `build_item_set` and `item_set_from_payload` refuse:
  - an empty set, or an item without claims;
  - a repeated `item_id`, or a repeated `claim_id` within an item;
  - blank text, padded ids or unpaired surrogates;
  - a `content_hash` that is not the SHA-256 of the document text;
  - any unknown field, such as `expected_answer` or a model label.
- **One source document per set:** a second item with the same source document content hash is refused.
- **Answer origin:** `answer_origin` is `REAL_AGENT_OUTPUT`, `PLANTED_ERROR` or `SYNTHETIC_NO_PLANTED_ERROR` (F4).

**Hash:** `item_set_content_hash` is the SHA-256 of `{"schema_version", "items"}`, as in plan section 3.1. Items are sorted by `item_id` and claims by `claim_id`. The optional `dataset_version_id` is provenance only and is not hashed.

**Blind view:** `blind_view(item)` is the only shape meant for annotators or a judge. It has `item_id`, `question`, the source document text, `answer` and `claims`. It never contains the origin or the risk level (F4).

## Risk assignment (`validation-risk-assignment/1`, F2)

Exactly one level (`HIGH`, `MEDIUM`, `LOW`) for every item of the item set. It has its own hash: `SHA-256(canonical_json({"schema_version", "item_set_content_hash", "levels"}))`. The risk level is not part of the item set hash.

## Human label set (`validation-labels/1`, D2, E5, F1)

**Label rules:**
- **Labels:** each claim has one raw label per annotator (`supported`, `contradicted`, `not_mentioned`, `unclear`) and a final label.
- **Annotators:** at least two (`MIN_ANNOTATORS = 2`), with `label_origin = "human"` and `annotation_isolation_attested = true`.
- **Agreed claims:** a claim with no disagreement has resolution `NOT_NEEDED`, no reference, and the agreed label as its final label.
- **Disagreements:** every disagreement needs `DISCUSSION` or `ADJUDICATION` and a non-blank resolution reference.

**Agreement:**
- **Percentage agreement:** the share of claims on which all annotators gave the same label.
- **Cohen's kappa:** for each pair of annotators, `(p_o - p_e) / (1 - p_e)` in exact fractions.
- **Undefined kappa:** when `p_e = 1` for any pair, the kappa is `null` with status `UNDEFINED_EXPECTED_AGREEMENT_ONE`. No division is made, and this is not an error.
- **More than two annotators:** the stored value is the mean of the pairwise kappas (Light's kappa). With two annotators this is exactly Cohen's kappa. This choice is mine and is recorded for the owner.

**Roll-up:** an answer is `GOOD` if all final labels are `supported`, `BAD` if any is `contradicted` or `not_mentioned`, and otherwise `EXCLUDED_UNCLEAR`.

**Parsing:** `label_set_from_payload` refuses:
- unknown or missing fields, or a payload for another item set;
- a wrong disagreement flag, `annotator_count`, `disagreement_count` or answer roll-up;
- a missing kappa status, or a kappa that contradicts its status;
- an agreement value that differs from the recomputed one.

**Hash:** `label_content_hash` is the SHA-256 of the canonical payload. Every raw label, final label, resolution and annotator id is part of it.

## `judge_validated` (plan 6.1 to 6.3)

```
judge_validated(request, manifest, record, evidence, *, now, confidence_level, false_accept_limits, false_reject_limit)
```

**Arguments:**
- **Explicit values:** the clock and the approved values are keyword arguments without defaults. A value other than the approved one (0.95; 0.05 / 0.10 / 0.15; 0.15) fails check 1.
- **Inputs:** `request`, `manifest` (`ManifestView`: hash, canonical payload text, binding), `record` (`ValidationRecordView`, the stored record fields) and `evidence` (`EvidenceBundle`).
- **Evidence:** the evidence bundle holds the item set, risk assignment, label set and label set tenant. It also holds the study, every registration and exposure on the item set, the per-item judge receipts and the verified dataset provenance hash.
- **Recomputed values:** the derivation recomputes every hash, count and Wilson bound itself.

**Result:** the first failing check returns `validated = False` with its reason code. Success returns `VALIDATED` with the exact `record_id` and `record_content_hash`.

**Errors:** an unexpected error inside a check returns that check's fallback code, never `VALIDATED`.

| Check | Reason codes |
|---:|---|
| 1 request, `now` timezone-aware UTC, approved values, input types | `REQUEST_INVALID` |
| 2 manifest present, payload canonical, hash equal to declared and requested, metric | `MANIFEST_MISSING`, `MANIFEST_HASH_MISMATCH`, `MANIFEST_METRIC_MISMATCH` |
| 3 binding `IMMUTABLE_MODEL_ID`, `PINNED_PROVIDER_REVISION`, or `LOCAL_WEIGHTS_DIGEST` with a 64-hex digest | `MODEL_BINDING_UNPINNED` |
| 4 record present, same tenant scope (`None` is unowned only) | `RECORD_MISSING`, `RECORD_TENANT_MISMATCH` |
| 5 record, item set, label set and risk assignment hashes (a revocation checks only its own hash) | `RECORD_CONTENT_HASH_MISMATCH`, `ITEM_SET_HASH_MISMATCH`, `RECORD_LABEL_SET_HASH_MISMATCH`, `RISK_ASSIGNMENT_HASH_MISMATCH` |
| 6 record manifest, metric, risk level and binding equal the request and manifest | `RECORD_IDENTITY_MISMATCH` |
| 7 current tip | `RECORD_SUPERSEDED` |
| 8 type and status; a `VALIDATED` record of a pilot study is invalid | `RECORD_REVOKED`, `PILOT_REJECTED`, `PILOT_INCONCLUSIVE`, `RECORD_REJECTED`, `RECORD_INCONCLUSIVE`, `RECORD_INVALID` |
| 9 study, source uniqueness, provenance, prior exposure, attempts, tuning | `STUDY_REGISTRATION_INVALID`, `ITEM_SET_HASH_MISMATCH`, `PROVENANCE_HASH_MISMATCH`, `PRIOR_ITEM_SET_EXPOSURE`, `TUNING_OVERLAP` |
| 10 our human label evidence, rebuilt from its payload | `LABEL_EVIDENCE_INVALID` |
| 11 statistics recomputed and eligible | `RECORD_STATISTICS_INCONSISTENT`, `PLANTED_ONLY_BAD_ANSWERS`, `RECORD_INELIGIBLE` |
| 12 validity `[valid_from, valid_until)`, at most 180 days | `VALIDITY_PERIOD_INVALID`, `RECORD_NOT_YET_VALID`, `RECORD_EXPIRED` |

**Check 9 in detail:**
- **Study:** the study must match the record. That covers id, tenant, the `CONFIRMATORY` kind, manifest, metric, item set and risk hashes, the planned size (the item count), and the approved confidence and limits.
- **Timing:** the study must be registered strictly before its first results were seen.
- **Completeness:** an unresolved error, from the record, the latest exposure or an `ERROR` receipt, gives `STUDY_REGISTRATION_INVALID`. It means the study is incomplete (E4).
- **Attestation:** an empty provenance attestation gives the same code.
- **Prior exposure:** another study's exposure seen at or before this study's first results counts as prior exposure (F3). So does a stored `item_set_had_prior_results` or a non-empty prior manifest list. Exposures of the same study never count.
- **Attempts:** `earlier_attempt_count` must equal the number of earlier registrations on the item set.
- **Tuning hashes:** they must be canonical, meaning sorted, unique and 64-hex. A list that is not canonical gives `TUNING_OVERLAP`, because the derivation cannot then show the list is disjoint.

**Check 11 in detail:**
- **Recomputation:** check 11 recomputes the counts from the label roll-up and the receipts, for the record's risk level only (F2). It uses `count_outcomes` and `stratum_rates` with the confidence level that was passed in.
- **Exact comparison:** every stored count, bound, limit and outcome-by-label count must equal the recomputed value exactly. Integers must be `int`, not `bool`.
- **Bad-answer origin:** bad answers that are all `PLANTED_ERROR` give `PLANTED_ONLY_BAD_ANSWERS` (E8). Under decision F4, any record without a `REAL_AGENT_OUTPUT` bad answer gives `RECORD_INELIGIBLE`. That includes synthetic-only records and records without bad answers.
- **Rates:** all three rates must be `PASS` with the minimum denominators met, otherwise `RECORD_INELIGIBLE`.

## External labelled sets (`external-label-source/1`, `external-labels/1`)

**Purpose:** for a human-labelled set made by others, such as ContractNLI or ConditionalQA, the annotator details are not ours. So the D2 rules cannot be checked: two blind annotators with recorded resolutions.

**Source description:** `ExternalLabelSource` records:
- the source name and `source_reference`;
- the `licence`;
- the SHA-256 of each source file (`file_hashes`);
- the source's own `labelling_statement` on how its labels were made, quoted from the source;
- `annotation_rules_verifiable = false`, which is fixed.

Its hash covers all of these, and the strict parser refuses any other field, such as an annotator count.

**Labels:** `ExternalLabelSet` maps every claim of an item set to a final label in our claim vocabulary. The mapping from the source's own labels to that vocabulary is made outside this module and documented with the set.

**Evidence:** `external_evidence(...)` returns:
- the measured per-level counts and rates;
- the status: a pilot gives `PILOT_REJECTED` on a rate breach and `PILOT_INCONCLUSIVE` otherwise; a confirmatory study always gives `INCONCLUSIVE`, with any breach visible in the rates;
- the finding `EXTERNAL_ANNOTATION_RULES_UNVERIFIABLE`.

**Never VALIDATED:** passing an external label set to `judge_validated` gives `LABEL_EVIDENCE_INVALID`. I made one choice here: a confirmatory breach is not called `REJECTED`, because the labels behind it cannot be checked either.

## Registry storage (migration `0022`, slice 3b)

`0022_judge_validation_registry.sql` creates five append-only tables. Their ORM models are in `storage/models.py`.

| Table | Model | Holds |
|---|---|---|
| `judge_validation_item_sets` | `JudgeValidationItemSetRecord` | the canonical item payload, its content hash, source document hashes and optional dataset provenance |
| `judge_validation_label_sets` | `JudgeValidationLabelSetRecord` | the human claim-level label payload with annotator count, agreement, kappa and disagreement count |
| `judge_validation_studies` | `JudgeValidationStudyRecord` | a pre-registered study: kind, manifest, metric, risk assignment, attempt ordinal, model binding, tuning hashes, attestation |
| `judge_validation_item_set_exposures` | `JudgeValidationExposureRecord` | one observed set of judge outputs for a study, with its unresolved error count |
| `judge_validation_records` | `JudgeValidationRegistryRecord` | one record: identity columns, the full `ValidationRecordView` payload, the evidence payload (receipts, eligibility findings, output hashes), reason, author |

Every row has a `row_hash`: a SHA-256 over all its other columns, with times normalised to UTC. Records also store `content_hash`, which is `validation.derivation.record_content_hash` of the view, the value a decision cites.

### Writer: `storage.validation_registry.JudgeValidationRegistry`

The writer methods are:
- `add_item_set`
- `add_label_set`
- `register_study`
- `record_exposure`
- `append_record`
- `revoke`

There is no update or delete method. A correction or a revocation is a new row whose `prior_record_id` is the current tip.

`append_record` does not accept a record from the caller. It reloads the study, item set, risk assignment, label set, registrations and exposures from the database and verifies each one. It then builds the record with `validation.registry_records.build_record`:
- **Breach.** A rate breach gives `REJECTED`, or `PILOT_REJECTED` for a pilot.
- **Pilot.** Any other pilot result gives `PILOT_INCONCLUSIVE`.
- **Confirmatory.** A confirmatory record is stored `VALIDATED` only if the pure `judge_validated` derivation accepts it at `valid_from`. Otherwise it is stored `INCONCLUSIVE`, with the blocking reason code in `evidence_payload.eligibility_findings` and no `valid_until`.

The allowed transitions follow plan section 4.3 (`check_transition`):
- a pilot cannot follow confirmatory evidence;
- a correction keeps the class of the tip;
- after a revocation, only a fresh validation on a different item set may follow;
- a revoked record cannot be revoked again.

An exact replay returns the existing record.

### Reader: tips and resolution

- **Current tip.** `current_tip(manifest_hash, metric_name, risk_level, tenant_id=… | unowned=True)` returns the current tip as a `ValidationRecordView`, with `is_current_tip` computed from the chain. If the identity has no record, it returns `None`.
- **Chain check.** The chain must be a single line, with one root and one tip. Every row on it is verified (row hash, payload hash, payload against columns) before the tip is returned.
- **Resolution.** `resolve(request, now=…)` builds `ManifestView` and `EvidenceBundle` from the same verified rows and returns `judge_validated(…)`. A missing record gives `RECORD_MISSING`. Any integrity failure gives `RECORD_CONTENT_HASH_MISMATCH`, never a validation.
- **Scope.** Reads need exactly one scope. A lookup for another tenant, risk level or metric returns nothing.

### Fail-closed choices made without asking

- Writes need an explicit tenant that exists. Unowned writes are refused.
- The model binding is declared at study registration and copied into the record. `MUTABLE_ALIAS` can be registered and recorded, but the record is `INCONCLUSIVE` and resolves `MODEL_BINDING_UNPINNED`.
- Records with a `dataset_version_id` are not built in this slice. The field is always `None`, so dataset provenance cannot be claimed without a verified dataset hash.
- `add_label_set` accepts only a `LabelSet`. An external label set, or a label file that does not parse as `validation-labels/1`, is refused. The database repeats this with `CHECK (label_origin = 'human')`, `annotator_count >= 2` and `annotation_isolation_attested`.
- Results cannot be recorded with a `seen_at` that is not after the study registration.
- A study whose latest exposure has unresolved judge errors cannot get a record.

### PostgreSQL guards (not yet verified against a live server)

- `judge_validation_registry_append_only()` refuses UPDATE and DELETE on all five tables.
- `judge_validation_records_lineage()` requires a successor to have the same tenant, manifest, metric and risk level as its prior. After a revocation, it also requires a fresh validation.
- `ux_judge_validation_records_root` allows one root per tenant scope and identity.
- `uq_judge_validation_records_prior` prevents branching.
- `ck_judge_validation_records_validity_window` caps `valid_until` at 180 days. The ORM declares it for PostgreSQL only, because SQLite has no `INTERVAL`; the repository and the derivation enforce the same limit.
- `enforce_tenant_parent` triggers tie label sets and studies to their item set, exposures to their study, and records to their item set, study and label set.

### Operator CLI: `python -m tools.registry.cli`

- `register-study --file registration.json` registers the item set and the study from a `judge-validation-registration/1` file. That file holds: `tenant_id`, `study_kind`, `manifest_hash`, `metric_name`, `items` (a `validation-item-set/1` payload), `risk_assignment` (a `validation-risk-assignment/1` payload), `model_binding_kind`, `model_binding_reference`, `tuning_content_hashes`, `provenance_attestation`, `registered_by` and `registered_at`.
- `record --file scored.json` reads a `judge-validation-scored-run/1` file. That file holds: `tenant_id`, `study_id`, `record_type`, `labels` (a `validation-labels/1` payload), `receipts` (`item_id`, `outcome`, `ambiguous_verdict_count` per item), `judge_outputs_content_hash`, `unresolved_error_count`, `resolved_judge_error_count`, `seen_at`, `valid_from`, `valid_until`, `recorded_by` and `reason`. The command records the exposure, then the label set, then one record per risk level present in the study.
- Unresolved errors record the exposure and exit 1 without a record.
- Unknown or missing fields, repeated JSON keys, non-JSON constants, naive timestamps and any refusal exit 1 and write nothing.
- The database comes from `DATABASE_URL`. If it is missing, the CLI exits 2 and names the variable. Output contains only ids, risk levels and statuses, never item, claim or label text.
- The CLI is operator-only. No API route, worker or background job calls it.

## Tests

| File | Tests |
|---|---:|
| `tests/validation/test_label_provenance.py` | 39 |
| `tests/validation/test_pure_derivation.py` | 127 |
| `tests/validation/test_external_label_sets.py` | 16 |

The fixtures in `tests/validation/judge_validation_fixtures.py` are small and invented. `test_pure_derivation.py` covers:
- every reason code;
- each of the 12 checks blocking `VALIDATED` on its own;
- the validity boundaries;
- an exhaustive run over all 4096 combinations of one breaker per check. Each combination must fail, with the code of its first broken check, unless no check is broken.
