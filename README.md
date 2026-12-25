# AI Evaluation Platform

This platform decides whether a new version of an AI agent may replace the current one. It runs both versions on the same test cases and records a decision with the evidence behind it. The problem it addresses: a new version can look better by chance on a small test set, and an LLM used as a judge can be wrong.

## How it works

```mermaid
flowchart LR
    subgraph eval["Evaluation path"]
        API["API<br/>POST /evaluations/trigger"] --> JOB[("pending job")]
        JOB --> W["evaluation worker"]
        W --> AG["agent under test<br/>(HttpAgentInvoker)"]
        AG --> EV["evaluators"]
        EV --> PG["paired gate<br/>(3.0.0 and 4.0.0)"]
        EV --> POL["policy engine"]
        PG --> POL
        POL --> DEC[("decision +<br/>evidence bundle")]
        DEC --> OUT[("outbox row")]
        OUT --> RELAY["outbox relay"] --> K1[["Kafka"]]
        DEC -. built, not wired yet .-> DEP["deployer"]
    end
    subgraph ingest["Ingestion path"]
        K2[["Kafka"]] --> CON["Kafka consumer"] --> EVT[("events")]
        EVT --> OBS[("observations")]
        EVT --> SIG[("base signals")]
        SIG -. built, not wired yet .-> DET["drift detectors"]
        DET -. built, not wired yet .-> REL["relationship analysis"]
        REL -. built, not wired yet .-> MEM["memory gate"]
        MEM -. built, not wired yet .-> RCA["root-cause analysis"]
    end
```

Solid lines run in today's processes (`ai-eval-platform-api`, `-evaluation-worker`, `-outbox-relay`, `-kafka-consumer`). Dashed parts are implemented and tested but no runtime entrypoint calls them: the detectors, relationship analysis, memory gate and RCA run only inside `orchestration/stages.py`, and `DeploymentExecutor` (`deployment/deployer.py`) is called only from tests. The paired gate runs only when the policy configures it; under the default 2.0.0 the evaluators feed the policy directly.

## Demo results

`python -m tools.demo.run` runs fixed scenarios on 200 LOW and 200 MEDIUM risk arithmetic cases. **The agent is scripted** (a lookup table with a seeded set of wrong answers) and the judge is a FAKE in-process class, so no model is called. The baseline gets 12 of 400 answers wrong. Results from [`docs/reports/R10_demo.md`](docs/reports/R10_demo.md):

| Scenario | 2.0.0 (default) | 3.0.0 (paired gate) | 4.0.0 (gate + per-case outcomes) |
|---|---|---|---|
| B. Candidate unchanged (same 12 wrong answers) | REVIEW `candidate_case_failures` | ALLOWED | ALLOWED |
| C. Candidate regressed (60 more wrong answers) | BLOCKED `pass_rate_regression` | BLOCKED `metric_meaningful_regression` | BLOCKED `metric_meaningful_regression` |
| D. One HIGH-risk case added, no reviewer | REVIEW `candidate_case_failures` | ALLOWED | INCONCLUSIVE `case_outcome_inconclusive` |
| F. 40 of 400 cases unclassified | REVIEW `candidate_case_failures` | ALLOWED | BLOCKED `dataset_not_fully_classified` |

2.0.0 sends any release with a failed case to review, even an unchanged one. 3.0.0 decides on the statistical gate and does not see risk levels. 4.0.0 adds the per-case view.

## The judge result

The frozen claim-support judge (prompt v3 on `gemini-3.5-flash-lite`) was run on 150 ContractNLI items, outside the repository. It accepted **26 of 100 bad claims** (Wilson 95% interval 0.184–0.354). Even the lower bound is above every false-accept limit the registry allows (0.05, 0.10 and 0.15 for HIGH, MEDIUM and LOW risk). Its verdicts therefore do not count toward a release: under 4.0.0 a judge counts only with a VALIDATED record in the judge validation registry, and this judge has none. Source: [`docs/reports/R10_writeup.md`](docs/reports/R10_writeup.md), section 6.

## Design decisions

- **Inconclusive is never a pass.** Missing, unmeasurable or underpowered evidence gives INCONCLUSIVE, and precedence is `blocked > review > inconclusive > allowed`. The deployer authorizes only an `allowed` decision ([`docs/policy/rules.md`](docs/policy/rules.md)).
- **Paired non-inferiority, not "no significant difference".** Both versions answer the same cases, and the candidate must be shown no worse than a declared margin. A small test that finds "no difference" proves nothing ([`docs/analysis_remediation_design.md`](docs/analysis_remediation_design.md), section 4.4).
- **Idempotent events and an outbox.** Delivery is at-least-once: a repeated event id is a no-op, and a Kafka offset is committed only after the database write. A decision and its event are written in one transaction, and the relay marks the event published only after the broker confirms it.
- **Append-only evidence.** A decision points to an evidence bundle with a content hash, and a resumed run refuses to change evidence behind an existing bundle. Case outcome rows and the judge registry tables are append-only; PostgreSQL triggers refuse UPDATE and DELETE.

## Quick start

Python 3.11 or later. From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -e ".[dev]"
python -m pytest -q --tb=short -rs
python -m tools.demo.run --output <a folder outside the repository>
```

The tests use in-memory SQLite and need no services. PostgreSQL and Kafka tests skip unless `DATABASE_URL` and the `KAFKA_*` variables in `.env.example` are set, so a green run without them does not test PostgreSQL or Kafka. The full demo takes about 10 minutes; `--per-level 10` gives a quick smoke run. Runtimes, database engines, recovery and dependencies: [`docs/operations.md`](docs/operations.md).

## Not done yet

- No judge is validated. A VALIDATED record needs a study with our own human labels (two annotators) and a pinned model; the frozen judge names a model alias, which can never be validated.
- No human review step exists yet, so a HIGH-risk case that needs review stays INCONCLUSIVE.
- Drift detectors, relationship analysis, the memory gate, RCA and the deployer are not called by any runtime. Relationship analysis has no null model: it reports co-occurrence, not cause.
- Nothing schedules `reconcile`, and Docker Compose has no worker or tenancy-admin service.
- The PostgreSQL suite was not rerun after the last policy change (the 4.0.0 selector), and no Kafka broker was available for the R10 work, so the Kafka tests did not run then.
- The claim extractor's error rate on real answers is not measured. All judge work is English only.

## Documentation

- [`docs/what_failed.md`](docs/what_failed.md): what did not work, and what changed because of it.
- [`docs/reports/R10_writeup.md`](docs/reports/R10_writeup.md) and [`docs/reports/R10_closeout.md`](docs/reports/R10_closeout.md): release decisions and the judge registry, with status per item.
- [`docs/policy/rules.md`](docs/policy/rules.md), [`docs/policy/semantics_changelog.md`](docs/policy/semantics_changelog.md): policy rules and decision versions.
- [`docs/evaluation/judge_validation_registry.md`](docs/evaluation/judge_validation_registry.md): when a judge may be trusted.
- [`docs/analysis_remediation_design.md`](docs/analysis_remediation_design.md): target design for the statistics and analysis layers.
- [`docs/operations.md`](docs/operations.md): installation details, runtimes, engines, recovery, layout and dependencies.
- [`docs/history/`](docs/history/): older reports still named in source docstrings. `archive/` holds the rest of the project history (local only).
