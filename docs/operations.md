# Operations reference

This is the previous `README.md`, moved here unchanged on 2026-12-25 when the README was rewritten as a short overview ([`../README.md`](../README.md)). The old title line and one-line tagline were dropped; relative link targets were changed from `docs/...` to paths relative to this folder. Paths shown in backticks are relative to the repository root.

## Installation

Python **3.11+** is required. From the repository root:

```bash
python -m venv .venv
# Windows:     .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Optional extras declared in `pyproject.toml` can be installed together with the
development extra when those runtimes are used, for example
`python -m pip install -e ".[dev,api,kafka,migrations]"`.

Verify the installation:

```bash
python -c "import ai_eval_platform; print('ai_eval_platform import OK')"
```

## Running the tests

```bash
python -m pytest -q --tb=short -rs
```

The suite runs against in-memory SQLite by default and needs no external
services. The stateful suites skip themselves automatically unless their
required environment is present:

- PostgreSQL integration tests in `tests/storage/test_postgres_integration.py`
  and `tests/integration/postgres_support.py` require `DATABASE_URL`.
- Kafka end-to-end and integration tests in
  `tests/e2e/test_kafka_to_postgres.py` and
  `tests/integration/test_real_kafka_integration.py` require
  `KAFKA_BOOTSTRAP_SERVERS` and the other `KAFKA_*` variables documented in
  `.env.example`; the end-to-end persistence path also requires `DATABASE_URL`.

For example, against a scratch PostgreSQL database and a running Kafka broker:

```bash
DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/ai_eval_storage_test \
KAFKA_BOOTSTRAP_SERVERS=localhost:9092 python -m pytest -q --tb=short -rs
```

> The PostgreSQL tests drop and recreate the schema, so point them at a scratch database.
>
> A green run without those variables does not validate PostgreSQL or Kafka
> behaviour; CI fails when required tests skip. The recorded baseline without
> external services is `2357 passed, 99 skipped`.

## Database engines

There are exactly two engine factories, and the choice is not left to the
caller:

| Factory | Used by | Pool policy |
| --- | --- | --- |
| `create_engine_for_postgres()` in `infrastructure/postgres.py` | every PostgreSQL engine: `storage.postgres.get_engine()` delegates to it, and the outbox relay and migration runner call it directly for a PostgreSQL URL | shared, described below |
| `create_engine_for_sqlite()` in `infrastructure/sqlite.py` | the migration runner and outbox relay when `DATABASE_URL` starts with `sqlite` | SQLAlchemy defaults |

`postgres_engine_options()` in `infrastructure/postgres.py` is the single
PostgreSQL pool policy: `pool_pre_ping=True` (a dead connection is replaced
before it is handed to a request), `pool_recycle=1800` seconds (connections are
not kept forever behind a proxy or firewall), `pool_size` from `DB_POOL_SIZE`
(default 10) and `max_overflow` from `DB_MAX_OVERFLOW` (default 20). Because it
is the only builder, the API's storage layer, the evaluation worker, the Kafka
consumers, the outbox relay and the migration runner contend for database
connections under the same limits instead of the relay and migrations silently
using different defaults. The two variables are read when an engine is created,
so changing them requires restarting the process.

`storage.postgres.get_engine()` rejects a SQLite `DATABASE_URL`: production
runtimes must not fall back to a file database just because the URL has the
wrong scheme. Runtimes that intentionally support SQLite (the migration runner
and the outbox relay) choose the SQLite factory from the URL scheme
explicitly.

SQLite keeps its own factory because there is no server-side connection pool:
sizing, pre-ping and recycling connections to a file do not address the failure
modes the PostgreSQL policy targets, and applying those options would suggest
tuning that does not exist. The test suite likewise builds its own in-memory
SQLite engines rather than going through either production factory. This is a
deliberate difference, not a second engine abstraction waiting to be unified.

## Executing evaluations

The API and evaluation worker form the durable job execution path. A call to
`POST /evaluations/trigger` persists a durable `pending` job row through
`ApiTriggerService` and returns the execution id. The separate
`ai-eval-platform-evaluation-worker` process claims pending rows, executes the
plan through the same continuation, renews the claim lease with a per-attempt
background renewal helper, applies retry policy, and fences writes with the
lease token so an attempt whose claim was superseded cannot overwrite newer
state. The production HTTP agent transport is `HttpAgentInvoker`, configured by
the `AI_EVAL_AGENT_*` variables in `.env.example`. The API never starts the
worker, a Kafka consumer, the outbox relay or the change trigger.

## Release decisions, the judge registry and the demo

A release decision is recorded under one of four decision semantics versions. All policy variables are unset by default, which gives 2.0.0.
- **2.0.0** is the default ruleset.
- **3.0.0** adds a paired statistical gate (`AI_EVAL_POLICY_STATISTICAL_GATE`).
- **4.0.0** adds per-case outcomes by risk level on top of the gate (`AI_EVAL_POLICY_CASE_OUTCOMES`). It needs the gate and an explicit `AI_EVAL_POLICY_VERSION`.
- **5.0.0** adds the run evidence rules to any of the three (`AI_EVAL_POLICY_RUN_EVIDENCE=enforced`). It needs an explicit `AI_EVAL_POLICY_VERSION`. A run with a hole or a contradiction makes the release `INCONCLUSIVE`, a run whose completeness nobody can prove makes it `REVIEW`. The decision lists the cases, both shares and its limitations (`GET /api/v1/decisions/{id}`: `run_evidence`, `limitations`).

The deployer authorizes only a catalog-consistent `allowed` decision of 2.0.0, 3.0.0, 4.0.0 or 5.0.0. Rules and variables: [`docs/policy/rules.md`](policy/rules.md); version history: [`docs/policy/semantics_changelog.md`](policy/semantics_changelog.md); case outcomes: [`docs/cases/case_outcomes.md`](cases/case_outcomes.md).

Under 4.0.0, an LLM judge counts only if the judge validation registry holds a current VALIDATED record for its manifest, metric, risk level and tenant. External label sets are refused, so they can never validate a judge. Rules: [`docs/evaluation/judge_validation_registry.md`](evaluation/judge_validation_registry.md). Operator CLI: `python -m tools.registry.cli`.

To run the end-to-end demo (deterministic, in-memory SQLite, scripted agent, FAKE judge, no model calls):

```bash
python -m tools.demo.run --output <folder outside the repository>
```

It writes `results.md`, `results.json` and per-scenario decision details. Expected and actual results: [`docs/reports/R10_demo.md`](reports/R10_demo.md). Write-up and close-out: [`docs/reports/R10_writeup.md`](reports/R10_writeup.md), [`docs/reports/R10_closeout.md`](reports/R10_closeout.md).

## Recovering an interrupted execution

A plan execution is durable at every stage, so an interrupted run does not have
to be thrown away. Two orchestrator calls cover the recovery surface:

```python
from ai_eval_platform.orchestration import SignalDrivenOrchestrator

# Continue one execution. Reuses the persisted matrix, the components that
# already succeeded, and the evaluation runs that already completed.
result = orchestrator.resume(execution_id)
print(result.release.decision_id, result.release.outcome)

# Continue everything that is abandoned, and report what was left behind.
report = orchestrator.reconcile(limit=25)
for item in report.results:
    print(item.execution_id, item.action, item.reason or item.outcome)
```

`resume` is reconciliation, not replay: the Expected Evaluation Matrix that was
written before the first attempt is reused, a component that reached an accepted
success is replayed from its persisted state, and only failed, blocked, skipped
or never-started work runs again. A retried component counts as a new attempt
(`attempt_count`), so history stays visible.

Every way to continue a job obeys the same limits: at most 3 attempts for the
job and at most 3 requests for one question. An answered case is not asked
again. A failed question is asked again only when `evaluation/repeat_policy.py`
allows it, which after most failures needs a harmless profile of the version.

It refuses, rather than guesses, when continuing would corrupt a decision:

| Refusal | Why |
| --- | --- |
| an evidence bundle already exists | that bundle is the immutable basis of a decision; changing the evidence behind it would rewrite the decision |
| the lease on the attempt is still live | another worker may still be writing to it |
| no matrix exists for the execution | there is nothing to reconcile against |
| the matrix was pinned to a different policy content hash | resuming under new rules would mix two evidence bases behind one decision |
| the job used its 3 attempts, or its last failed question must not be repeated | the reason names the code: `LIMIT_REACHED`, `NEVER_REPEATED` or `NOT_PROVEN_HARMLESS`; start a new job for more |
| the executor has no `resume` hook | the release slice alone has no stage graph to continue |

### Leases: telling a live attempt from a dead one

Every running execution carries a claim — `lease_owner` and `lease_expires_at`
on `plan_executions`. A `running` row whose lease has lapsed belongs to a worker
that is gone and may be taken over; a live lease is never stolen. Terminal rows
hold no claim, and a row from before leases existed has none, which makes it
reclaimable once observed.

One function, `release/job_recovery.py`, recovers such a job for the worker, for
`reconcile` and for a direct `resume`. In one transaction it closes the lost
runs and their open requests, counts the lost attempt once, and asks the repeat
rule about the interrupted question. Then it hands the job over, or ends it as
`failed` with `WORKER_LOST` as the first failure and the reason why it is not
repeated. If another worker or sweep was faster, nothing happens.

Each job is recovered in its own savepoint. When that fails, nothing of this job
changes and the next job takes its place, so one bad job does not block the
queue. One log line, `the job of a lost worker could not be recovered`, names
the `execution_id` and the `error_type`. The error text is not logged. The job
is tried again at the next claim or sweep, and the line then appears again.

A worker checks its lease, by owner and token, in the transaction that opens a
run. Without the lease it stores no run and sends no request.

For orchestrator executions the lease lasts `DEFAULT_LEASE_TTL` (5 minutes) and
is renewed at every stage boundary of an orchestrated run, so a long stage does
not make a healthy worker look dead. A single orchestrator stage that runs
longer than the TTL can still be mistaken for an abandoned attempt because the
orchestrator itself has no background heartbeat; the evaluation worker's
per-attempt lease renewal is a separate mechanism for claimed jobs.

### Scheduling reconciliation and retries

Nothing in this repository schedules `reconcile` automatically: there is no
scheduled sweep and no distributed lock, so `reconcile` is a call you make from
whatever owns your cadence (a cron job, a queue consumer, an operator).
Evaluation jobs are different: the evaluation worker polls and claims pending
jobs itself, renews the claim lease and schedules retries according to
`AI_EVAL_WORKER_*` and `AI_EVAL_AGENT_*` settings. A `reconcile` sweep

* reads `running` executions with a lapsed lease first, oldest first, and then
  `failed` ones that still have attempts left, newest first;
* does not read a `failed` job at its attempt limit any more. Its
  `error_message` keeps the reason, and a direct `resume` still reports it;
* first recovers a job with a lapsed lease as described above; a job that may
  not be repeated is reported as `ended`. One whose recovery fails is
  `skipped` with `RECOVERY_FAILED` and the error type, unchanged, and does not
  count towards `limit`;
* continues a `failed` job only when it has attempts left and the rule allows
  its last failed question; otherwise it is `skipped` with the reason code and
  nothing is changed;
* counts its own failed attempts, and such a job stays `failed`;
* resumes each one through the same executor, completion barrier and policy as a
  first run — a sweep cannot produce a decision a normal run would refuse;
* never aborts: an execution it cannot resume is reported as `skipped` with the
  reason, so one broken row does not starve the backlog;
* has no backoff, but stops at the limits. A job that has attempts left and may
  not continue is reported by every sweep that reads it.

The change trigger continues its own `failed` jobs under the same rules and
reports `refused` with the reason code otherwise.

`reconcile` is idempotent: a resumed execution is no longer a candidate.

Covered by `tests/orchestration/test_resume_path.py`,
`tests/orchestration/test_lease_and_reconcile.py`, and the PostgreSQL tests in
`tests/integration/test_postgres_release_deployment.py`. The separate
API-to-worker execution path is covered by `tests/worker/`.

## Layout

| Path | Purpose |
| --- | --- |
| `src/ai_eval_platform/schemas/` | event envelope and typed events (`extra="forbid"`, locked event types) |
| `src/ai_eval_platform/ingestion/` | Kafka consumer, retry consumer, DLQ, outbox relay, event router |
| `src/ai_eval_platform/infrastructure/` | configuration, Kafka adapters, SQLite and PostgreSQL factories |
| `src/ai_eval_platform/storage/` | SQLAlchemy models, repositories, sessions |
| `src/ai_eval_platform/migrations/` | SQL migrations and runner, shipped as package data (23 SQL files `0000`–`0022` plus expectations; `0018` adds evaluator identity, see `docs/reports/R10_phase1.md`; `0019` adds the decision semantics version; `0020` adds statistical gate evidence, see `docs/reports/R10_phase2c_summary.md`; `0021` adds `case_outcomes` and `0022` the judge validation registry, see `docs/reports/R10_registry_postgres_verification.md`) |
| `src/ai_eval_platform/evaluation/` | plans, plan executor and engines including `HttpAgentInvoker` |
| `src/ai_eval_platform/statistics/` | statistical comparison and evaluation-result summaries |
| `src/ai_eval_platform/planning/`, `routing/`, `policy/` | planning services, agent routing and policy gates |
| `src/ai_eval_platform/release/`, `orchestration/` | release decisions, leases, reconcile, API trigger and change-trigger code |
| `src/ai_eval_platform/worker/` | evaluation worker claim/lease/renewal/retry/fencing loop |
| `src/ai_eval_platform/monitoring/`, `analysis/`, `memory/`, `root_cause/` | signals, detectors, relationship analysis, memory gate, RCA |
| `src/ai_eval_platform/security/`, `tenancy/` | auth/security audit helpers and tenant ownership/attestation |
| `src/ai_eval_platform/observability/` | metrics and tracing helpers |
| `src/ai_eval_platform/contract/` | evidence contract models and validation helpers |
| `src/ai_eval_platform/deployment/`, `features/` | deployment/rollback helpers and feature aggregation |
| `src/ai_eval_platform/api/` | FastAPI app and routers |
| `src/ai_eval_platform/entrypoints/` | one composition root per runtime |
| `docker/`, `docker-compose.yml` | container layer and Compose profiles `core`, `messaging`, `tools` |
| `tools/` | CI gates and packaging import check |
| `tests/` | unit, contract, integration, e2e |

The distributable package is discovered from `src/` (`where = ["src"]` in
`pyproject.toml`). `pythonpath` is deliberately left empty in pytest configuration
so tests import the installed package rather than hiding packaging problems.
`schemas` is part of the package as `ai_eval_platform.schemas`, not a top-level
package. One-off development scratchpad files are excluded from the wheel.

## Runtimes

| Console script | Role |
| --- | --- |
| `ai-eval-platform-api` | HTTP API |
| `ai-eval-platform-kafka-consumer` | Kafka ingestion |
| `ai-eval-platform-kafka-retry-consumer` | retry ingestion |
| `ai-eval-platform-outbox-relay` | publishes outbox rows to Kafka |
| `ai-eval-platform-evaluation-worker` | claims pending evaluation jobs, executes through `ApiTriggerService`, renews lease, retries and fences writes with the lease token |
| `ai-eval-platform-migrate` | applies migrations; `--check` lists pending ones (requires `DATABASE_URL`) |
| `ai-eval-platform-health` | configuration and import probe |
| `ai-eval-platform-tenancy-admin` | tenant creation and legacy ownership attestation CLI |
| `ai-eval-platform-input-retention` | removes stored input text older than `--older-than-days` and keeps its SHA-256; dry run unless `--apply`; nothing starts it automatically |
| `ai-eval-platform-gap-report` | read-only list of one tenant's most frequent refusals and coverage gaps |
| `ai-eval-platform-import-dataset` | stores one finalized dataset version of one tenant from a JSON file; never overwrites; `data_class` and `quality_status` must come from the file or an option |
| `ai-eval-platform-store-profile` | stores one agent profile version of one tenant from a JSON file; never overwrites |

Exit codes: 0 clean shutdown, 2 invalid configuration, 1 runtime failure.

## Agent types and profiles

- **A type with a planning strategy** (today only `agentic_rag`) is planned by that strategy. Its profile does not change the plan.
- **Any other type** is planned from the newest stored profile of the evaluated version (`ai-eval-platform-store-profile`). The dataset must declare cover for the selected requirement types.
- **Without a strategy and without a profile** the trigger answers 409 with the code `PROFILE_MISSING` in the ledger.

| Profile | Requirement type | Metrics | Dataset capability |
|---|---|---|---|
| Always | `answer_correctness` | `exact_match`, or the listed metrics | None |
| A tool that writes, or tools without a name | `tool_execution_correctness` | `expected_actions` | `tool_use` |
| Only tools that read | `tool_selection` | `tool_usage` | `tool_use` |
| `retrieval: YES` | `retrieval_recall`, `groundedness` | `retrieval`; `groundedness`, `citation` | `retrieval`, `grounding` |

`UNKNOWN`, and `YES` for `planning`, `memory`, `multi_turn` or `multi_agent`, give a gap in the plan and in the ledger (`NOT_OBSERVABLE`). It does not stop the evaluation.

## Metrics of an agent version

`POST /api/v1/agents/versions` takes an optional list `requested_metrics`, for example `["answer_text", "expected_actions"]`. It is stored in the `config` of the version.

- **Without the list**, the plan requires the default metrics, including `exact_match`.
- **With the list**, the plan requires every listed metric. `exact_match` is required only if it is listed. The other default metrics stay required.
- An unknown, repeated or empty entry, and an empty list, are refused with HTTP 422.
- The dataset version must name each metric that is not a default one in `requirement_types_covered` and `metrics_covered`.
- A different list alone is not a change of the agent and starts no evaluation.
- `capabilities` never request a metric.

The agent receives the registered name of a version in `context.agent_version` and its id in `context.agent_version_id`.

## Compare two shop agent versions

`python -m tools.full_run.compare` compares two versions that a running shop agent server serves, through its own PostgreSQL container, API and worker. It never starts that server and never reads a provider key. `docs/reports/phase_5_real_comparison.md` has the options, the commands for a real model and the meaning of each result.

Docker Compose defines seven services under profiles `core`, `messaging` and
`tools`: `postgres`, `kafka`, `migrate`, `api`, `kafka-consumer`,
`kafka-retry-consumer` and `outbox-relay`. There is no Compose service for the
evaluation worker or tenancy admin. `docker/Dockerfile` installs
`.[api,kafka,migrations]` and defaults to `ai-eval-platform-api`.

The API never starts the relay, the change trigger, the worker or a consumer.
No runtime entrypoint starts the signal-driven change-trigger scheduler; the
API trigger → pending job → evaluation worker path is the implemented
evaluation execution path. Drift detectors, RCA, the memory gate and
relationship analysis are wired in the orchestration stage graph and tests but
are not invoked by runtime entrypoints.

## Dependencies

Declared runtime dependencies in `pyproject.toml` are:

| Package | Imported by / purpose |
| --- | --- |
| `pydantic>=2.0` | `src/ai_eval_platform/schemas/` event envelopes |
| `SQLAlchemy>=2.0` | `src/ai_eval_platform/storage/` models and repositories |
| `fastapi>=0.110` | API application and routers |
| `psycopg[binary]>=3.1` | PostgreSQL DBAPI driver required by storage, migrations, worker and runtimes |
| `numpy>=1.26` | numerical statistical primitives in `src/ai_eval_platform/statistics/` |
| `scipy>=1.11` | hypothesis tests and intervals in `src/ai_eval_platform/statistics/` |
| `prometheus-client>=0.20` | metrics exposition; `observability/` falls back to an internal registry if absent |

Optional extras in `pyproject.toml`:

- `dev`: `pytest>=8.0`, `httpx2>=2.0.0`, `pytest-xdist>=3.6`, `ruff>=0.6`
- `kafka`: `confluent-kafka>=2.3`, `PyYAML>=6.0`
- `migrations`: `SQLAlchemy>=2.0`, `psycopg[binary]>=3.1`
- `oidc`: `PyJWT[crypto]>=2.8`, `httpx>=0.27`
- `api`: `uvicorn>=0.30`, `uvicorn[standard]>=0.30`
- `otel`: `opentelemetry-api>=1.25`, `opentelemetry-sdk>=1.25`, `opentelemetry-exporter-otlp-proto-grpc>=1.25`

Please add a dependency to `pyproject.toml` only together with code that
imports it. The implemented modules are listed in the Layout section above and
are not placeholders.
