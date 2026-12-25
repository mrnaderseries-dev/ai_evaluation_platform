# Presentation cleanup (2026-12-25)

Goal: a stranger understands the project in five minutes. No behaviour change: no file under `src/`, `tests/`, `tools/`, `configs/`, `docker/` or `.github/` was edited, and no SQL migration was touched.

## 1. Reference scan before moving

Scope searched (fixed-string, by file name): `src/`, `tests/`, `tools/`, `docker/`, `configs/`, `.github/`, `.clinerules/`, `pyproject.toml`, `docker-compose.yml`, `README.md`, `CLAUDE.md`, `docs/`, `.dockerignore`, `.gitignore`, `.env.example`.

| Candidate | Referenced by | Kind of reference | Read by code/tests/CI/packaging? |
|---|---|---|---|
| `Kafka_analysis.md` | `infrastructure/kafka/config.py`, `ingestion/dlq.py`, `ingestion/producer.py`, `tests/ingestion/conftest.py`, `tests/ingestion/test_consumer_offsets.py`, `configs/kafka.yaml` | docstrings and YAML comments | no |
| `FIX_1.md` | `tests/release/test_session_factory_serialization.py` | docstring | no |
| `metrice.md` | `planning/strategies.py:232` | comment | no |
| `deepseek.md` | `memory/gate.py:3` | docstring | no |
| `deepseek_2.md` | `tests/release/conftest.py`, migration `0005_release_decision_slice.sql:9` | docstring, SQL comment | no |
| `STATUS_REPORT.md` | `CLAUDE.md` lines 3 and 103; several `docs/reports/*.md` as text | docs | no |
| `deeepseeek1.md`, `deeepseeek2.md` | `CLAUDE.md` line 103 | docs | no |
| `INVESTIGATION.md`, `MIGRATION_DIAGNOSIS.md`, `MMMD.md` | scratch scripts in `src/ai_eval_platform/scratchpad/` that *write* these names; notes | write targets of unrun scripts, notes | no |
| `RREPORT.md`, `THE_RRREPORT.md`, `final_report.md`, `finishing.md`, `meaning.md`, `new_report.md`, `testing.md`, `statistical_analysis_layer.md`, `investgation.md`, `gitdiffstat.txt`, `tests_names.txt` | only the notes `src/ai_eval_platform/INVESTIGATION.md`, `investgation.md` and scratchpad `.txt` files | note mentions | no |
| `archive_plan.md`, `deeepseeek3.md` | none (`archive/MANIFEST.md` names `archive_plan.md` as text) | — | no |
| `_a3_tmp_wheel/` | none | — | no |
| `scratchpad/` (root) | `.dockerignore:24` (an exclude pattern); docs mention `scratchpad/neg.py` as text | ignore pattern | no |
| `src/ai_eval_platform/scratchpad/` | `tools/packaging/import_check.py` (`EXCLUDED_MODULES`), `tests/test_package_imports.py` (`result.excluded == len(EXCLUDED_MODULES)`), `pyproject.toml` (`exclude`), `.github/workflows/ci.yml:69` (ruff `--exclude`) | **read by tools and tests** | **yes, so left in place** |
| `src/ai_eval_platform/INVESTIGATION.md`, `MIGRATION_DIAGNOSIS.md`, `investgation.md` | scratch scripts and notes only; not package data (`package-data` covers only `migrations/*.sql` and `expectations.json`) | notes | no |

The root `INVESTIGATION.md`, `MIGRATION_DIAGNOSIS.md` and `investgation.md` were byte-identical to their `src/ai_eval_platform/` copies, and `MMMD.md` was identical to `investgation.md`. All copies were moved and none was deleted.

## 2. Moves

29 top-level moves (51 files, 1,518,275 bytes in total: 27 single files plus `_a3_tmp_wheel/` with 1 file and `scratchpad/` with 23 files). Before the moves a preflight confirmed that every source existed and no destination existed. Each move used `mv -n`. Each item was hashed before and after (SHA-256; directories by a tree digest), and all 29 matched. Each move is recorded with its hash in `archive/MANIFEST.md`, section "Presentation cleanup moves (2026-12-25)". No target name already existed, so no rename was needed.

| # | From | To |
|---:|---|---|
| 1 | `Kafka_analysis.md` | `docs/history/Kafka_analysis.md` |
| 2 | `FIX_1.md` | `docs/history/FIX_1.md` |
| 3 | `metrice.md` | `docs/history/metrice.md` |
| 4 | `deepseek.md` | `docs/history/deepseek.md` |
| 5 | `deepseek_2.md` | `docs/history/deepseek_2.md` |
| 6 | `STATUS_REPORT.md` | `docs/history/STATUS_REPORT.md` |
| 7–22 | `INVESTIGATION.md`, `MIGRATION_DIAGNOSIS.md`, `MMMD.md`, `RREPORT.md`, `THE_RRREPORT.md`, `archive_plan.md`, `deeepseeek1.md`, `deeepseeek2.md`, `deeepseeek3.md`, `final_report.md`, `finishing.md`, `investgation.md`, `meaning.md`, `new_report.md`, `statistical_analysis_layer.md`, `testing.md` | `archive/reports/<same name>` |
| 23–24 | `gitdiffstat.txt`, `tests_names.txt` | `archive/logs/<same name>` |
| 25–27 | `src/ai_eval_platform/INVESTIGATION.md`, `MIGRATION_DIAGNOSIS.md`, `investgation.md` | `archive/reports/src/ai_eval_platform/<same name>` (source path kept, as in the earlier manifest's `archive/logs/src/...` entries) |
| 28 | `_a3_tmp_wheel/` | `archive/stale/_a3_tmp_wheel/` |
| 29 | `scratchpad/` | `archive/scripts/scratchpad/` |

References that now name a moved file by its bare name, left unchanged because editing source, tests, configs or SQL was out of scope: the docstrings and comments listed in section 1, `configs/kafka.yaml`, and migration `0005` (its checksum is recorded). All of these still resolve by name in `docs/history/`.

## 3. Left in place, and what each is

| Path | What it is | Why left |
|---|---|---|
| `src/ai_eval_platform/scratchpad/` | one-off development scripts, excluded from the wheel | read by `tools/packaging/import_check.py` and asserted by `tests/test_package_imports.py` |
| `ai_agent_evaluation/` | a folder holding only `.git` and `.gitattributes` (an embedded Git repository; its metadata was not read) | instructed not to touch |
| `ai_evaluation_platform/` | the same structure: only `.git` and `.gitattributes` | instructed not to touch |
| `.env` files | only `.env.example` exists at the root: the template of variable names. No `.env` file exists. | instructed not to touch; contents not printed |
| `specs/001-mlops-change-eval/` | a feature specification set (`spec.md`, `plan.md`, `plan-generated.md`, `tasks.md`, `gap-analysis.md`) for "Change-Driven MLOps Agent Evaluation", created 2026-10-31 | instructed not to touch |
| `migrations/` (root) | 13 SQL files `0000`–`0012` plus `expectations.json`. Each SQL file is byte-identical to the packaged copy in `src/ai_eval_platform/migrations/`, which has 23 (`0000`–`0022`). It is an older, partial copy; the packaged one is used. | instructed not to touch; recorded as an owner decision in the earlier manifest |
| `memory/gate.py` (root) | a single Python file that differs from `src/ai_eval_platform/memory/gate.py`; nothing in tests, tools, CI or packaging names it | outside the requested list; for owner decision |
| `__pycache__/`, `build/` (root) | bytecode and build output | now ignored by `.gitignore` |

## 4. Other changes

- `.gitignore`: added `archive/`, `build/`, `_a3_tmp_wheel/`, `__pycache__/`.
- `CLAUDE.md`: two pointers updated to the new locations: line 3 (`docs/history/STATUS_REPORT.md`, plus `docs/reports/`) and line 103 (`docs/history/STATUS_REPORT.md`, `archive/reports/deeepseeek1.md`, `archive/reports/deeepseeek2.md`). Nothing else changed.
- `README.md`: rewritten (90 lines). The diagram edges were checked in code:
  - API → `ApiTriggerService` (`api/release_routes.py`, `api/lifecycle.py`);
  - worker → `ApiTriggerService` → `EvaluationPlanExecutor` with `build_http_agent_invoker` (`entrypoints/evaluation_worker.py`, `orchestration/api_trigger.py`);
  - release service → paired gate (`release/statistical_gate.py` → `statistics/paired_gate.py`, only when `rules.statistical_gate` is set) and policy engine;
  - decision and outbox row in one transaction (`release/service.py`, comment at the enqueue);
  - Kafka consumer → router → `EventRepository.insert_ignore_duplicates` → `_project_event_by_id`, which persists the observation and base signal (`entrypoints/composition.py`, `storage/repositories.py`);
  - detectors → relationship → memory gate → RCA order from `orchestration/stages.py` `stages_for` (RCA off by default).
- **Deviation from the brief:** the brief listed the deployer among the solid "runs today" edges. `DeploymentExecutor` (`deployment/deployer.py`) has no caller outside its own package and tests, so the README draws it dashed, "built, not wired yet", and says why.
- `docs/operations.md`: the previous README from "## Installation" onward, unchanged except that relative link targets were rewritten from `docs/...` to paths relative to `docs/`. The old title line and tagline were dropped; a short header says this.
- `docs/what_failed.md`: one page, four items, each claim cited. Judge numbers come only from `docs/reports/R10_writeup.md`. Relationship analysis is marked reviewed, not measured. For the larger model, it says that no file records an expectation.
- **Process slip:** one shell command during this work included `git --version`. It prints the Git client version and reads no repository data, but CLAUDE.md forbids Git commands, so it is recorded here. No other Git command was run, and no Git metadata was read.

## 5. Verification

All runs used `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe` (Python 3.12.0, package installed in editable mode). They ran after the last change to README, `docs/operations.md`, `docs/what_failed.md`, `CLAUDE.md` and `.gitignore`. This report was written afterwards.

| Check | Label | Evidence |
|---|---|---|
| Every Markdown link in `README.md`, `docs/what_failed.md`, `docs/operations.md`, `CLAUDE.md` resolves | TESTED AND PASSED | script check: 0 broken links. Backticked paths also checked; the only non-matches are the literal `docs/...` in the operations header and `results.md` (a demo output name) |
| Full suite, `DATABASE_URL` unset (`python -m pytest -q --tb=short -rs`) | TESTED AND PASSED | `6046 passed, 120 skipped, 21 xfailed, 5 warnings in 1394.48s (0:23:14)`, EXIT=0. Every skip is `DATABASE_URL` or `KAFKA_BOOTSTRAP_SERVERS` gated. The count equals the last recorded run in `R10_demo.md`. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | `modules found in src: 290`, `imported from the wheel: 290`, `import failures: 0`, 13 scratchpad modules excluded, `RESULT: OK`, EXIT=0 |
| Demo, default settings (`python -m tools.demo.run --output <TEMP>\presentation-cleanup-demo`) | TESTED AND PASSED | EXIT=0 in 654 s. All 20 rows match `docs/reports/R10_demo.md` "Actual results", including B, C, D and F as shown in the README |
| Quick-start install steps against `pyproject.toml` | INSPECTED ONLY | `requires-python = ">=3.11"`, extra `dev` exists (pytest, httpx2, pytest-xdist, ruff), editable install is supported by setuptools ≥ 68. Not executed, so the current environment was left as it was. |
| PostgreSQL and Kafka behaviour | NOT TESTED | no `DATABASE_URL` and no broker |
| `ai-eval-platform-migrate --check` | NOT TESTED | requires `DATABASE_URL` |
| No model or network call | INSPECTED ONLY | no model was called; the demo uses the scripted agent and FAKE judge |
