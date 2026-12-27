# CLAUDE.md

Stable guidance for agents working in `ai-evaluation-platform`. Current status, test counts and open gaps live in `docs/history/STATUS_REPORT.md` (historical ledger) and `docs/reports/`, not here.

## What this project is

An AI agent evaluation platform. Agent changes and runtime events flow in through Kafka and are persisted in PostgreSQL. The implemented evaluation execution path is API trigger → durable pending job (`ApiTriggerService`) → evaluation worker → release decision from persisted statistical comparison evidence, policy gates and signals. Signal-driven orchestration stages (drift detectors, root-cause analysis, memory gate and relationship analysis) exist in the orchestrator stage graph and tests, but are not wired into runtime entrypoints.

## Layout

| Path | Responsibility |
|---|---|
| `src/ai_eval_platform/schemas/` | event envelope and typed events (`extra="forbid"`, locked event types) |
| `src/ai_eval_platform/ingestion/` | Kafka consumer, retry consumer, DLQ, outbox relay, event router |
| `src/ai_eval_platform/infrastructure/` | configuration, Kafka settings/adapters, SQLite and PostgreSQL factories |
| `src/ai_eval_platform/storage/` | SQLAlchemy models, repositories, PostgreSQL sessions |
| `src/ai_eval_platform/migrations/` | SQL migrations and the runner (shipped as package data) |
| `src/ai_eval_platform/evaluation/`, `statistics/`, `planning/`, `routing/`, `policy/` | plans, execution, HTTP agent invoker, statistical comparison, planning, routing and policy gates |
| `src/ai_eval_platform/release/`, `orchestration/` | release decisions, leases, reconcile, API trigger and change-trigger code |
| `src/ai_eval_platform/worker/` | evaluation worker claim loop, per-attempt lease renewal, retry scheduling and lease-token fencing |
| `src/ai_eval_platform/monitoring/`, `analysis/`, `memory/`, `root_cause/` | signals, detectors, relationship analysis, memory gate and root-cause analysis |
| `src/ai_eval_platform/security/`, `tenancy/` | auth/security audit helpers and tenant ownership/attestation |
| `src/ai_eval_platform/observability/` | metrics and tracing helpers |
| `src/ai_eval_platform/contract/`, `deployment/`, `features/` | evidence contract models, deployment helpers and feature aggregation |
| `src/ai_eval_platform/api/` | FastAPI app and routers |
| `src/ai_eval_platform/entrypoints/` | one composition root per runtime |
| `docker/`, `docker-compose.yml` | container layer (profiles `core`, `messaging`, `tools`; no worker or tenancy-admin service) |
| `tools/` | CI gates and the packaging import check |
| `tests/` | unit, contract, integration, e2e |

## Runtimes

One codebase, independent processes. Each is a console script and builds only its own dependencies.

| Script | Role |
|---|---|
| `ai-eval-platform-api` | HTTP API |
| `ai-eval-platform-kafka-consumer` | Kafka ingestion |
| `ai-eval-platform-kafka-retry-consumer` | retry ingestion |
| `ai-eval-platform-outbox-relay` | publishes outbox rows to Kafka |
| `ai-eval-platform-evaluation-worker` | claims pending evaluation jobs, executes through `ApiTriggerService`, renews leases, retries and fences writes with the lease token |
| `ai-eval-platform-migrate` | applies migrations; `--check` lists pending ones (requires `DATABASE_URL`) |
| `ai-eval-platform-health` | configuration and import probe |
| `ai-eval-platform-tenancy-admin` | tenant creation and legacy ownership attestation CLI |
| `ai-eval-platform-input-retention` | removes stored input text older than `--older-than-days` and keeps its SHA-256; dry run unless `--apply`; nothing starts it automatically |
| `ai-eval-platform-gap-report` | read-only list of one tenant's most frequent refusals and coverage gaps |
| `ai-eval-platform-import-dataset` | stores one finalized dataset version of one tenant from a JSON file; never overwrites; `data_class` and `quality_status` must come from the file or an option |
| `ai-eval-platform-store-profile` | stores one agent profile version of one tenant from a JSON file; never overwrites |

Exit codes: 0 clean shutdown, 2 invalid configuration, 1 runtime failure.

The API never starts the relay, the change trigger, the worker or a consumer. Do not add background threads to the API process. The Dockerfile installs `.[api,kafka,migrations]` and defaults to the API command.

## Commands

```bash
python -m pytest -q --tb=short -rs
python -m tools.packaging.import_check
ai-eval-platform-migrate --check
```

Stateful tests need `DATABASE_URL`; Kafka tests need `KAFKA_BOOTSTRAP_SERVERS` and the other `KAFKA_*` variables from `.env.example` (Kafka-to-PostgreSQL e2e also needs `DATABASE_URL`). Worker/agent settings are named in `.env.example` (`AI_EVAL_WORKER_*`, `AI_EVAL_AGENT_*`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, identity/session and outbox names). Without them those tests skip, and a green run without them does not validate PostgreSQL or Kafka behaviour. CI fails when they skip. `ai-eval-platform-migrate --check` also requires `DATABASE_URL`.

## Invariants (do not break)

- Delivery is at-least-once with idempotent consumers. It is not exactly-once.
- A Kafka offset is committed only after the destination write succeeded.
- An outbox row is marked published only after the broker confirmed it.
- Configuration is validated before resources are acquired. Errors name variables, never values.
- Event types are locked. A new event type needs an explicit update of `tests/contract/test_event_type_locking.py`. Each event class has exactly one definition; other modules re-export it.
- Migrations are SQL files shipped inside the package. The API does not apply them at startup.
- `schemas` is part of the package (`ai_eval_platform.schemas`). Do not reintroduce a top-level `schemas` directory.
- The built wheel must import cleanly in a clean virtual environment outside the repository. `tools.packaging.import_check` proves it.
- Never weaken, delete or skip a test to make a run pass.

## Working agreements with the owner

- The local workspace is the source of truth. The Git repository is outdated: do not run Git commands, do not read Git metadata, do not commit or push.
- Do not add code comments. Put explanations in documentation.
- Do not create placeholders or fake implementations. If something cannot be completed, report it as BLOCKED with the exact reason.
- Report verification honestly with these labels: TESTED AND PASSED, TESTED AND FAILED, INSPECTED ONLY, NOT TESTED, BLOCKED. A scenario is passed only if a command was executed after the final change and its output was recorded.
- Never print secrets. Variable names only.
- Preserve existing files. Before moving or deleting one, inspect it and search every reference.

## Design references

- `docs/analysis_remediation_design.md` is the design reference for any change to statistical comparison, the policy gate, drift and baselines, signal identity, root-cause analysis, relationship analysis or observability metrics. Read the relevant section before planning such work. It describes a target design, not implemented behavior.
- `docs/analysis_audit.md` is the historical v1 audit. Do not edit it. Its corrections are in section 2.8 of the design.

## Implemented and not wired

Implemented in the current tree:

- evaluation worker runtime (`ai-eval-platform-evaluation-worker`) with pending job claiming, per-attempt lease renewal, retry scheduling and lease-token fencing;
- durable pending-job boundary for API-triggered evaluations (`POST /evaluations/trigger` → pending row → worker);
- 27 packaged SQL migrations (`0000`–`0026`), the migration runner and the tenancy-admin CLI;
- statistical release gate (decision semantics 3.0.0: `statistics/paired_gate.py`, `policy/statistical_gate.py`, `release/statistical_gate.py`, evidence table from migration `0020`), wired into the release service but used only when the pinned ruleset configures `statistical_gate` (`AI_EVAL_POLICY_STATISTICAL_GATE` with `AI_EVAL_POLICY_VERSION`); it is not enabled by default, and without it decisions stay on 2.0.0;
- `HttpAgentInvoker` production HTTP transport for the agent under evaluation.

Not implemented or not wired to runtime entrypoints:

- no scheduled `reconcile` sweep; reconcile remains a manual orchestrator call;
- no Kafka-to-change-trigger job creation and no runtime scheduler for `change_trigger`; `AI_EVAL_CHANGE_TRIGGER` is intentionally absent;
- drift detectors, RCA, memory gate and relationship analysis are wired only in `orchestration/stages.py` and tests, not invoked by API/worker runtime;
- no evaluation worker or tenancy-admin service in `docker-compose.yml`.

See `docs/history/STATUS_REPORT.md` (dated Phase A4 ledger) and `archive/reports/deeepseeek1.md` / `archive/reports/deeepseeek2.md` for history and verification records.
