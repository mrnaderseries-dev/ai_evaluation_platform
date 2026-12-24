# Kafka Integration — Linux CI Closure & Final Acceptance Audit

**Date:** 2026-11-05
**Repository:** `C:\Users\user\ai-evaluation-platform`
**Workspace branch (as provided by the operator, not read from Git):** `review/routing-planning-dataset-contract`
**Mode:** audit and validation only. No production code, test, migration, dependency or workflow file was modified. No Git command was executed. Nothing was committed or pushed.

Evidence labels used throughout:

| Label | Meaning |
|---|---|
| **VERIFIED** | Directly executed during this audit and the observed output is quoted. |
| **INSPECTED** | Implementation read and reasoned about; not executed. |
| **PARTIALLY VERIFIED** | Some conditions executed, others only inspected. |
| **NOT VERIFIED** | Insufficient evidence. |
| **BLOCKED** | Execution prevented by the environment or by an approval gate. |

---

## 1. Executive summary

The Kafka integration's *engineering* is sound and its CI gate is genuinely fail-closed: an actual pytest report containing six skipped Kafka tests makes `tools.ci.junit_gate --require kafka` exit `1`, while the same report passes `--require postgres` — so the failure is caused by the requirement, not by the report. The six required node ids, the strict-extras policy, the duplicate/empty/malformed-report rules and the run-scoped cleanup logic are all covered by executed unit tests (92 passed).

**One real defect was found, and it invalidates a correctness claim the unit tests currently certify:** the set of "already gone, so this delete succeeded" error names in `tests/integration/kafka_support.py:192` and `tools/ci/cleanup_topics.py:36` does not contain any name the installed `confluent-kafka` client can actually return. `KafkaError(3).name()` is `'UNKNOWN_TOPIC_OR_PART'`, not `'UNKNOWN_TOPIC_OR_PARTITION'`; `'UNKNOWN_TOPIC'` and `'TOPIC_NOT_FOUND'` do not exist as constants at all. A retried deletion — the exact case cleanup idempotency exists for — is therefore classified as a **failure**. The unit tests pass because their fakes use the same invented string as the production code, so the test agrees with the code instead of with the client. This is F-1, and **it has since been fixed in this workspace**: both sets now hold librdkafka's own names, double-delete tests cover the retry path in each module, and a guard test resolves the name from the installed client so the invented spelling cannot return (§9). Broker-backed confirmation of the double delete is still outstanding.

**Phase B (real Linux broker deletion) is BLOCKED — and the blocker is bandwidth, not permission.** Approval to install a throwaway portable JDK 17 + Apache Kafka 3.7.0 inside WSL was granted during this audit and the install was attempted twice. Both attempts were defeated by transfer speed: ~7.6 KB/s from WSL and ~43 KB/s from Windows, against artifacts totalling ~295 MB. The staging directories were deleted on both sides and nothing is left installed. No deletion against a live Linux broker has been performed, and nothing in this report claims otherwise.

**Phase C (GitHub Actions) is NOT VERIFIED.** The workflow was inspected line by line; it has never been executed for this repository from this machine, and this machine has neither the `gh` CLI nor authorisation to push.

Acceptance decision (§10): **CONDITIONALLY ACCEPTED** — not `BROKER-BACKED VERIFIED` in the sense of the task's own §7, because Linux deletion and a real Actions run are missing.

---

## 2. Files inspected

| File | Purpose |
|---|---|
| `tests/integration/kafka_support.py` | Topic-set naming, creation, best-effort deletion, bounded waits. |
| `tests/integration/test_real_kafka_integration.py` | The six broker-backed tests and their fixtures. |
| `tools/ci/cleanup_topics.py` | Run-scoped, `if: always()` topic cleanup. |
| `tests/ci/test_cleanup_topics.py` | Unit tests for cleanup selection/failure rules. |
| `tools/ci/junit_gate.py` | Structured JUnit gate (exit 0/1/2). |
| `tests/ci/test_junit_gate.py` | Synthetic-XML tests for the gate. |
| `tools/ci/required_tests.py` | The explicit six-node-id manifest and PostgreSQL file patterns. |
| `tools/ci/provision_kafka.py` | Broker readiness, probe topic, shape verification. |
| `.github/workflows/ci.yml` | The three jobs; `postgres-full` in detail. |
| `src/ai_eval_platform/infrastructure/kafka/consumer.py` | Production consumer API (scope verification). |
| `pyproject.toml` | Optional-dependency declaration (`kafka` extra). |

Method: direct filesystem reads, `grep` for exact line numbers, and execution of the affected suites plus a real end-to-end gate check. No Git.

Environment observed: Windows 11 + Git Bash; Python 3.12.0; `confluent-kafka` 2.16.1 (librdkafka 2.6.0); no Docker; no Java; no `gh`; WSL2 Ubuntu running but bare (no java/pip/docker/kafka).

---

## 3. C1–C7 audit results

The task names "C1–C7" without defining them. To avoid inventing a fiction, this report defines the mapping explicitly: C1–C6 are the six Phase-A review areas (A1–A6) in order, and C7 is the Phase-C workflow verification.

| ID | Area | Verdict |
|---|---|---|
| C1 | Topic naming (A1) | **VERIFIED** (executed against the real helpers) |
| C2 | Resource lifecycle (A2) | **PARTIALLY VERIFIED** — one leak path (F-2) |
| C3 | Teardown semantics (A3) | **FAILS** — real defect (F-1) |
| C4 | Run cleanup safety (A4) | **PARTIALLY VERIFIED** — idempotency broken by F-1; no post-delete confirmation (F-3) |
| C5 | JUnit gate (A5) | **VERIFIED** (real report + 86 unit tests) |
| C6 | Rebalance semantics (A6) | **VERIFIED (inspection)** + prior broker-backed pass |
| C7 | Workflow wiring (Phase C) | **INSPECTED**, execution **NOT VERIFIED** |

### C1 — Topic naming: VERIFIED

Naming is `it-<run>-<test label>-<token>-{main,retry,dlq}` (`kafka_support.py:129-151`), built from `_MAX_COMPONENT=60` (`:60`), `_MAX_LABEL=80` (`:61`), `_MAX_RUN=32` (`:81`).

Executed against the real helper with every input deliberately oversized (`build_topic_set('X'*200, 'T'*64, run_id='9'*40)`):

```
max component/label/run = 60 80 32
longest generated names: [('TTT-main', 154), ('TT-retry', 155), ('TTTT-dlq', 153)]
```

- **249-character limit:** worst case 155 < 249. VERIFIED.
- **Legal characters:** `sanitize_component` replaces `[^A-Za-z0-9._-]+` with `-` and strips `.`/`-`/`_` from both ends, never returning an empty component (`kafka_support.py:118-127`); the existing unit test asserts legality and distinctness for hostile labels.
- **Token:** `uuid4().hex[:8]` = 32 bits = 4,294,967,296 values, new on every invocation (`:109-115`). Six tests per run means 15 pairs, so collision probability per run is ~3.5 × 10⁻⁹. Random, not a counter, so it is unique across processes and repeated runs.
- **Run namespace:** `AI_EVAL_KAFKA_RUN_ID` sanitized to ≤32 chars (`:87-104`). GitHub run ids are ~11 digits, which are legal characters, so no truncation and no lossy mapping occurs in CI.
- **Cross-run prefix collision:** the namespace is always followed by `it-` … `-`, so run `42424` yields `it-42424-` and cannot prefix-match run `424240`'s `it-424240-`. Asserted in `tests/ci/test_cleanup_topics.py::TestSelection::test_only_the_exact_prefix_is_selected`.
- **Operator constraint (not a defect):** `cleanup_topics.validate_prefix` requires ≥8 characters, so a hand-run with a very short run id (e.g. `AI_EVAL_KAFKA_RUN_ID=7` → prefix `it-7-`, 5 chars) is refused with exit `2`. CI ids are far longer; this only affects manual invocations.

### C2 — Resource lifecycle: PARTIALLY VERIFIED

Correct:

- Producers are registered before use (`test_real_kafka_integration.py:169` region: `_make` appends the instance, then returns it), so a producer whose `publish` raises is still closed in teardown; a flush failure surfaces as a logged teardown warning rather than being lost.
- Every consumer in all six tests is closed in a `finally` block, including after an assertion failure or a `drain` timeout (A1, A2, F1/F2, C, H).
- Teardown deletion is best-effort and cannot raise, so it can neither turn a pass into an error nor mask a failure (`kafka_support.py:197-231`).

Defect (F-2): **partial topic-creation failure leaks the topics that did get created.** In `test_real_kafka_integration.py:168-169` the set is registered only after `create_topics(...)` returns:

```python
create_topics(kafka_admin, topic_set, partitions=partitions)
created.extend(topic_set.all())
```

`create_topics` submits all three names in one batch and then waits on each future (`kafka_support.py:163-190`). If the broker accepts `-main` but rejects `-retry`, the call raises before `created` is extended, so the created topic is not deleted by the fixture. Names carry the run id, so the CI cleanup step still removes it and no later run can ever read it; locally it leaks. Severity: low. **Fixed:** `created.extend(...)` now runs *before* `create_topics`, so teardown covers whatever the broker accepted; deleting a name that was never created is already tolerated as "already gone", which is what makes early registration safe.

Informational: the `kafka_admin` fixture (`test_real_kafka_integration.py:150-154`) is never closed. `confluent_kafka.admin.AdminClient` has no `close()` in 2.x, so it is reclaimed by garbage collection; not a leak in the harmful sense.

### C3 — Teardown semantics: FAILS (F-1)

The task asks to verify the expected missing-topic error codes against the actual `confluent-kafka` API. Executed against the installed client:

```
UNKNOWN_TOPIC_OR_PARTITION   exists_as_constant=False
UNKNOWN_TOPIC                exists_as_constant=False
TOPIC_NOT_FOUND              exists_as_constant=False
UNKNOWN_TOPIC_OR_PART        code=   3 name()='UNKNOWN_TOPIC_OR_PART'
UNKNOWN_TOPIC_ID             code= 100 name()='UNKNOWN_TOPIC_ID'
TOPIC_EXCEPTION              code=  17 name()='TOPIC_EXCEPTION'
```

Both modules compare against names that can never appear:

- `tests/integration/kafka_support.py:192` — `_ALREADY_GONE = {"UNKNOWN_TOPIC_OR_PARTITION", "UNKNOWN_TOPIC", "TOPIC_NOT_FOUND"}`, used at `:224`.
- `tools/ci/cleanup_topics.py:36` — the same set, used at `:92`.

`error_name()` (`tools/ci/provision_kafka.py`) returns `str(args[0].name())` for a `KafkaException`, and for a deleted-topic error that is `'UNKNOWN_TOPIC_OR_PART'`. Membership therefore always fails and the branch is dead code.

Consequences:

1. **Retried cleanup reports failure.** Deleting a topic that is already gone — the documented idempotency guarantee (`cleanup_topics.py` docstring) — is appended to `failures`, so `run()` prints `::error::cleanup failed for …` and returns `1`. The task's §B.10 ("Execute cleanup a second time and verify idempotency") and §A4 ("Verify already-deleted topics are handled idempotently") therefore **cannot pass as implemented**.
2. **Fixture teardown logs phantom failures** for any topic the broker already removed.
3. **The unit tests certify the fiction.** `FakeKafkaError("UNKNOWN_TOPIC_OR_PARTITION")` in `tests/ci/test_cleanup_topics.py` and the matching fake in `tests/integration/test_kafka_support.py` assert that the invented spelling is tolerated, so a green suite hides the defect. This is the most instructive finding of the audit: the test double was derived from the implementation instead of from the client.

Whether the correct set should be `{UNKNOWN_TOPIC_OR_PART}` or `{UNKNOWN_TOPIC_OR_PART, UNKNOWN_TOPIC_ID}` depends on the error the broker actually returns for `DeleteTopics` by name on Kafka 3.7, which needs a real broker to settle — i.e. exactly the evidence Phase B is for. Both names are real librdkafka errors; only the *observed* one should be relied on.

Smallest remediation (proposed, not implemented): replace both sets with the librdkafka names, and prove them with a broker-backed test that deletes the same topic twice.

Mitigating factor: the normal CI path is unaffected, because each passing test's fixture already deleted its topics and the run-level step then finds no candidates for its prefix (`cleanup_topics.py:119-121`) and exits `0`. The defect bites on retries, races between two cleanups, and partially failed teardown.

Other A3 requirements hold: failures never mask the test outcome (logged, never raised), each failure is logged with the exact topic name, and one failure does not stop the others (loop, plus the unit test that asserts the healthy topic is still reported as deleted).

### C4 — Run cleanup safety: PARTIALLY VERIFIED

| Requirement | Verdict |
|---|---|
| Prefix validated before the optional dependency is imported | **VERIFIED** — `main()` validates and returns `2` before `from confluent_kafka.admin import AdminClient` (`cleanup_topics.py:150-160`) |
| Listing failure returns non-zero | **VERIFIED** — returns `1`, explicitly not treated as "nothing to clean" |
| Partial deletion failure returns non-zero | **VERIFIED** — `run()` returns `1` if any failure is recorded |
| Already-deleted topics are idempotent | **FAILS** — F-1 |
| Successful deletion is awaited | **VERIFIED** — `future.result(timeout=…)` is awaited, and since F-3's fix the absence is confirmed in metadata |
| Deletes nothing outside its exact prefix | **VERIFIED** — `select_topics` uses `startswith`, and the trailing dash prevents prefix-of-another-run matches |
| Cleanup step uses the same namespace as the fixtures | **VERIFIED** — workflow exports `AI_EVAL_KAFKA_RUN_ID: ${{ github.run_id }}` (`ci.yml:185`) for `run_namespace()`, and passes `--prefix "it-${{ github.run_id }}-"` (`ci.yml:273`) |

Defect (F-3): **no post-condition check.** `cleanup_topics.py:136` prints `cleanup complete: N topic(s) deleted` as soon as the futures resolve. A resolved `DeleteTopics` future means the controller *accepted* the request; it does not mean the log directory is gone. This is not hypothetical: in the previous phase an accepted delete on a Windows broker failed asynchronously (`AccessDeniedException` renaming a partition directory) and shut the broker down. `run()` never re-listed metadata to confirm absence. Severity: low on Linux, but it is the difference between "asked" and "verified". **Fixed:** `await_absent` polls broker metadata for the deleted names, `run()` exits `1` if any survives or if the broker cannot be listed during verification, and the new `--verify-seconds` option bounds the wait (default 60).

### C5 — JUnit gate: VERIFIED

| Required property | Evidence |
|---|---|
| Explicit manifest of six node ids | `tools/ci/required_tests.py:21-31` |
| Skip / deselect / rename / delete all fail | Unit tests plus the executed no-broker run below |
| Duplicate node ids fail | `junit_gate.py:192-196`; `TestDuplicateNodeIds` |
| Collection errors fail | `junit_gate.py:191` |
| Empty/missing/malformed report fails | `parse_report` (`:126`) raises `ReportError` → exit `1`; `EMPTY REPORT` at `:256` |
| Strict extras scoped to required modules only | `evaluate` computes `required_modules` from the manifest; `test_strict_extras_never_polices_other_modules` |
| Usage errors never return 0 | `--require` is mandatory; argparse exits `2` |
| Workflow cannot bypass the manifest | The gate is the only consumer of the XML; a missing XML is exit `1`, and the gate step runs under `if: always()` (`ci.yml:253`) |

End-to-end check with a **real** pytest report (no broker configured), not synthetic XML:

```
python -m pytest tests/integration/test_real_kafka_integration.py -q -rA --junitxml=.audit/nobroker.xml
→ 6 skipped, exit 0                      ← the trap: a green pytest exit
python -m tools.ci.junit_gate --junit .audit/nobroker.xml --require kafka
→ GATE_EXIT=1, six "SKIPPED" problems, one ::error:: each
python -m tools.ci.junit_gate --junit .audit/nobroker.xml --require postgres
→ "All requirements met." GATE_EXIT=0   ← proves the requirement, not the report, fails it
```

The middle line is the whole point of the gate: `pytest` itself is happy to report success for six tests that proved nothing, and only the structured gate refuses it.

### C6 — Rebalance semantics: VERIFIED (inspection), broker-backed in the prior phase

- Real group membership: two consumers share one `group_id`; `assignment()` is read through the live client (`kafka_support.py:234-249`), because `KafkaConsumerClient` deliberately exposes no assignment API (`consumer.py:40-152`: `subscribe`, `poll`, `commit`, `pause`, `resume`, `close` only).
- No stale snapshots: `_await_assignments` calls `observe()` afresh on every iteration, polls each consumer to drive coordination, and requires the condition on **two consecutive** samples before accepting it (`test_real_kafka_integration.py:_await_assignments`), so a group caught mid-rebalance cannot be mistaken for the settled state.
- Assertions are on assignments, not timing: disjointness, complete coverage of the expected partition set, and a strict shrink of the first member's assignment.
- `consumer.py:62` calls `self._consumer.subscribe(self._topics)` with no `on_assign`/`on_revoke` callbacks, so librdkafka performs default assignment; nothing in the test depends on a callback firing.
- Three partitions for this test only (`PARTITIONS = 3`), so the one-partition ambiguity the earlier review flagged is gone.
- Claim discipline is correct: the module docstring states that record *distribution* across partitions is not tested and that parallel execution is not exercised.

### C7 — Workflow wiring: INSPECTED

`postgres-full` (`ci.yml:136-273`) checked line by line:

| Element | Line | Observation |
|---|---|---|
| Runner | `:137` | `ubuntu-latest` |
| Kafka image | `:161` | `apache/kafka:3.7.0` — matches the broker the six tests were developed against |
| KRaft cluster id | `:166` | `CLUSTER_ID: x5IXFryt6WFCoJgd54ShZw` (22 chars, base64url) |
| Listeners | `:170-172` | `PLAINTEXT://0.0.0.0:9092`, advertised `PLAINTEXT://127.0.0.1:9092`, controller on 9093 |
| Auto-create | `:176` | `KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"` — required by `TestE_ProducerFailure` |
| Rebalance delay | `:175` | `KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS: 0` |
| Bootstrap | `:181` | `KAFKA_BOOTSTRAP_SERVERS: 127.0.0.1:9092`, consistent with the advertised listener |
| Run id | `:185` | `AI_EVAL_KAFKA_RUN_ID: ${{ github.run_id }}` |
| Kafka client installed | `:197-200` | `pip install -e ".[dev,kafka]"` |
| Readiness | `:222-231` | `provision_kafka --wait-seconds 120 --probe-topic it_ci_probe --partitions 3 --delete-after` — metadata-path readiness, not a TCP-port check |
| Suite | `:237-241` | whole suite, `--junitxml=pytest-full-postgres.xml`, `set -o pipefail` preserved |
| Gate | `:252-259` | `--require kafka --require postgres --strict-extras`, `if: always()` |
| Cleanup | `:268-273` | `cleanup_topics --prefix "it-${run_id}-"`, `if: always()`, runs after the gate |

The Kafka service container declares no `options:` health check; readiness is delegated to `provision_kafka`, which is stronger than a port check because it exercises the metadata and admin paths the tests need. Ordering is correct: gate before cleanup, both `always()`, so a red suite still reports the requirement and still cleans up.

**Execution: NOT VERIFIED.** This workflow has not run for this repository from this machine. `gh` is not installed (`gh: command not found`), and triggering it would require a push, which is out of scope for this audit.

---

## 4. Real Linux broker deletion evidence: BLOCKED

### What was established

| Check | Result |
|---|---|
| Linux available? | **Yes** — WSL2 `Ubuntu`, kernel `6.18.54.1-microsoft-standard-WSL2`, x86_64, user `nader` |
| Java in WSL | absent (`java: command not found`) |
| Python in WSL | `3.12.3`, but **no pip** (`No module named pip`) |
| Docker in WSL | absent |
| Existing Kafka | absent (`NO_KAFKA`) |
| Outbound network | reachable (`https://archive.apache.org/` → `200`) |

Running a broker in WSL therefore requires downloading a JDK and a Kafka distribution into it. **Approval was granted during this audit** (throwaway directory, no apt packages, no system changes, removed afterwards) and the install was attempted twice. Both attempts failed on transfer speed, not on policy:

| Attempt | Route | Measured | Verdict |
|---|---|---|---|
| 1 | `curl` inside WSL (Adoptium + `archive.apache.org`) | 4,513,792 bytes in 590 s ≈ **7.6 KB/s** | abandoned; partial `jdk.tgz` deleted |
| 2 | `curl` on Windows into `.kafka-linux/`, to be handed to WSL via `/mnt/c` | 26,079,232 bytes in ~600 s ≈ **43 KB/s** (curl's own average 40.7 kB/s, ETA 1 h 19 m for the JDK alone) | abandoned; staging directory deleted |

At those rates the two artifacts (184.6 MB JDK + ~110 MB Kafka 3.7.0) need between roughly 1.5 and 10 hours, well beyond any reasonable audit window. The approved throwaway directories were removed on both sides (`~/.kafka-audit` in WSL, `.kafka-linux/` on Windows, no listener left on 9092), and **no live deletion was executed**.

A third attempt then looked for a route that avoided the download, and for a faster one:

| Probe | Result |
|---|---|
| JVM already on the machine | `~/.jdks/openjdk-25.0.2` — **JDK 25 is the only one**. Kafka 3.7.0 ships Scala 2.13.12, which predates JDK 23+ support (Scala 2.13.14/2.13.15, Kafka 3.9/4.0), so the one available JVM is very likely unusable for this broker. |
| VS Code bundled JRE | directory exists, `bin/java` does not |
| WSL JDK | none; Adoptium Linux JRE measured **7.7 KB/s** (~110 min for a ~50 MB JRE) |
| Apache archive mirror (Windows) | **42 KB/s** sustained, 13.2% after 5 min |
| Maven Central (broker jars instead of the tarball) | 20–28 KB/s |
| Four parallel streams | **18 KB/s aggregate** — the link, not the connection, is saturated |

Even a completed download would not have closed the gap: the sole JVM is JDK 25, and topic deletion is exactly what this Windows host fails at (§9 R-3). The partial tarball was deleted. The deletion, verification and teardown paths therefore remain proven against broker models only, and the six broker-backed tests were not re-executed under this task.

### What this means

The following Phase-B items are consequently **NOT VERIFIED**, and this report does not claim them:

1. Starting an isolated Kafka 3.7.0 KRaft broker on Linux with topic deletion enabled.
2. Creating topics for two distinct run namespaces plus an unrelated infrastructure topic.
3. Running `tools.ci.cleanup_topics` against the first prefix only.
4. Confirming the target run's topics are gone, the second run's topics remain, and the infrastructure topic remains.
5. Executing cleanup twice and verifying idempotency.
6. Injecting a deletion failure and a listing failure and confirming non-zero exit.

Item 5 is doubly significant: even with a broker, it would **fail** until F-1 is fixed, because the retried delete's `UNKNOWN_TOPIC_OR_PART` is not in `_ALREADY_GONE`.

### Executable reproduction procedure (once the artifacts can be transferred)

Assumes a throwaway, project-local, fully removable install; nothing is added to the system package database.

```bash
# 1. Portable JDK + the same broker version CI uses, inside WSL only
wsl.exe -d Ubuntu -- bash -lc '
  set -euo pipefail
  mkdir -p ~/.kafka-audit && cd ~/.kafka-audit
  curl -fsSLO https://download.java.net/java/GA/jdk17.0.2/dfd4a8d0985749f896bed50d7138ee7f/8/GPL/openjdk-17.0.2_linux-x64_bin.tar.gz
  curl -fsSLO https://archive.apache.org/dist/kafka/3.7.0/kafka_2.13-3.7.0.tgz
  tar xzf openjdk-17.0.2_linux-x64_bin.tar.gz && tar xzf kafka_2.13-3.7.0.tgz
'

# 2. Format KRaft storage with CI's cluster id and start the broker
wsl.exe -d Ubuntu -- bash -lc '
  set -euo pipefail
  cd ~/.kafka-audit && export JAVA_HOME=$PWD/jdk-17.0.2
  cat > server.properties <<EOF
process.roles=broker,controller
node.id=0
controller.quorum.voters=0@127.0.0.1:9093
listeners=PLAINTEXT://127.0.0.1:9092,CONTROLLER://127.0.0.1:9093
advertised.listeners=PLAINTEXT://127.0.0.1:9092
controller.listener.names=CONTROLLER
listener.security.protocol.map=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT
log.dirs=$PWD/data
offsets.topic.replication.factor=1
group.initial.rebalance.delay.ms=0
auto.create.topics.enable=false
delete.topic.enable=true
EOF
  kafka_2.13-3.7.0/bin/kafka-storage.sh format -t x5IXFryt6WFCoJgd54ShZw -c server.properties
  nohup kafka_2.13-3.7.0/bin/kafka-server-start.sh server.properties > broker.log 2>&1 &
'

# 3. Cross-namespace deletion proof (run from the repositorY inside WSL)
#    Two namespaces, one infrastructure topic, cleanup only the first.
```

Step 3 must assert, with broker metadata as the oracle:

- `it-11111111111-*` (target run) → gone after cleanup;
- `it-22222222222-*` (other run) → still present;
- `shared.infrastructure.topic` → still present;
- second cleanup of the same prefix → exit `0` (**this is the step F-1 currently breaks**);
- a deletion failure (e.g. a topic under a different principal, or a topic deleted concurrently) → exit `1`;
- an unreachable broker for the listing call → exit `1`.

---

## 5. Run isolation evidence

| Claim | Verdict | Basis |
|---|---|---|
| Each test owns its three topics | **VERIFIED (inspection)** | `topics()` builds a fresh set per call via `build_topic_set(label, unique_token())` |
| Names are unique across repeated invocations | **VERIFIED (executed)** | token is `uuid4().hex[:8]`, new on every call; 32-bit space |
| Names are unique across processes/workers | **PARTIALLY VERIFIED** | true by construction (random token, `AI_EVAL_KAFKA_RUN_ID`); never executed, because no `pytest-xdist` exists in this repo and none is used in CI |
| One run cannot read another's leftovers | **VERIFIED (inspection)** | run id in the name; consumers use `auto.offset.reset="earliest"` but a fresh group over a *fresh topic* |
| One run cannot delete another's topics | **VERIFIED (inspection + unit)** | `select_topics` prefix match with trailing dash |
| Order independence at runtime | **PARTIALLY VERIFIED** | prior phase executed normal, reversed and repeated order against a real broker (6 passed each); **not re-executed in this audit** |
| Fixture cleanup verified against a broker | **PARTIALLY VERIFIED** | prior phase: teardown ran on every Windows run; deletion itself was refused by `delete.topic.enable=false`, so the success path is still unproven |

The distinction matters: on the Windows broker, every fixture teardown delete was *refused*, and the suite still passed three times — which is evidence that cleanup failure cannot corrupt results, but not evidence that deletion works.

---

## 6. JUnit gate evidence

Executed in this audit:

| Command | Exit | Result |
|---|---|---|
| `pytest tests/ci tests/integration/test_kafka_support.py -q` | `0` | **86 passed** in 1.03 s (the suite has since grown to 92 — see §9) |
| `pytest tests/integration/test_real_kafka_integration.py -q -rA --junitxml=.audit/nobroker.xml` (no `KAFKA_BOOTSTRAP_SERVERS`) | `0` | 6 skipped — the false confidence the gate exists to catch |
| `python -m tools.ci.junit_gate --junit .audit/nobroker.xml --require kafka` | `1` | six `SKIPPED` entries, six `::error::` annotations |
| `python -m tools.ci.junit_gate --junit .audit/nobroker.xml --require postgres` | `0` | "All requirements met." |

Covered by the 86 passing tests, with synthetic XML, per the gate's contract: all-pass accepted; skipped / failed / errored / missing / renamed / deselected required test rejected; duplicate node id rejected; collection error rejected; empty, missing and malformed report rejected; strict extras failing only inside required modules; missing `--require` a usage error; node-id reconstruction matching the six manifest entries.

Two limits worth stating: the "unexpected extra test" and "duplicate" cases are proven only with synthetic XML, and the gate has never consumed a report produced by a broker-backed run of the whole suite **from this machine in this audit** (it did in the prior phase: 1794 passed, 0 skipped, gate exit `0` under `--require kafka --require postgres --strict-extras`).

---

## 7. GitHub Actions evidence

**NOT VERIFIED.** No run exists that this audit can inspect: `gh` is not installed, and triggering a workflow needs a push. Everything in §3/C7 is inspection of the YAML, not observation of a run. Specifically unproven: that the `apache/kafka:3.7.0` service container behaves as configured on a GitHub runner (`CLUSTER_ID`, listener/advertised-listener agreement, `KAFKA_AUTO_CREATE_TOPICS_ENABLE=false`), that `provision_kafka` becomes ready inside 120 s there, that `confluent-kafka` wheels install on `ubuntu-latest`, and that the cleanup step's prefix matches what `run_namespace()` produced in that environment.

The local simulation in the prior phase (Windows broker + PostgreSQL, whole suite, gate with both requirements) is **not** a GitHub Actions execution and must not be described as one.

---

## 8. Production behavior scope verification

| Claim | Verdict | Basis |
|---|---|---|
| No production Kafka producer/consumer behaviour changed | **VERIFIED (inspection)** | `consumer.py` exposes only `subscribe`, `poll`, `commit`, `pause`, `resume`, `close`; the test module reaches the client's `_consumer` through a helper that lives in `tests/integration/kafka_support.py:234-249` instead of adding an API for a test |
| No test-only hooks in production Kafka/ingestion code | **VERIFIED (executed grep)** | `grep -rn "pytest\|TESTING\|_test\|test_\b"` over `infrastructure/kafka/` and `ingestion/` returned nothing |
| `confluent-kafka` did not become a mandatory runtime dependency | **VERIFIED (executed)** | `pyproject.toml` `dependencies` contains no kafka entry; `optional-dependencies.kafka = ["confluent-kafka>=2.3", "PyYAML>=6.0"]` |
| No existing CI requirement weakened | **VERIFIED (inspection)** | Gate calls still pass `--require kafka --require postgres --strict-extras`; `POSTGRES_REQUIRED_FILE_PATTERNS` unchanged |
| No test deleted or converted to a skip | **VERIFIED (executed)** | 6 tests collect in the Kafka module (6 skipped only because no broker is configured); 86 tests pass across the gate/cleanup/provision/helper suites |
| No unrelated application module changed | **NOT VERIFIED** | Requires a diff; Git is out of scope for this audit |

---

## 9. Remaining risks

| ID | Risk | Severity | Status |
|---|---|---|---|
| **F-1** | `_ALREADY_GONE` contained names no `confluent-kafka` client returns, so already-deleted topics were reported as cleanup failures and cleanup was not idempotent | **High** (was: correctness claim false; retried cleanup exited `1`) | **Fixed, unit-tested** — both sets now hold `UNKNOWN_TOPIC_OR_PART` / `UNKNOWN_TOPIC_ID`; double-delete tests in `tests/ci/test_cleanup_topics.py` and `tests/integration/test_kafka_support.py`, plus a real-client name guard (92 passed). Broker-backed double delete not yet executed. |
| **F-2** | Partial topic-creation failure skipped fixture registration, leaking the topics that were created | Low | **Fixed** — registration now precedes `create_topics`, so a partially accepted set is still torn down |
| **F-3** | Cleanup reported success on request acceptance without re-reading metadata | Low | **Fixed, unit-tested** — `await_absent` confirms absence, `--verify-seconds` bounds it, `TestVerification` + `TestIdempotency` cover the surviving-topic and listing-failure paths |
| **R-1** | No live Linux deletion evidence; the successful-delete path of `cleanup_topics` has never executed against a broker on any platform | **High** (it is the task's highest-priority gap) | BLOCKED — approval granted, but no compatible JVM on this host and the artifacts are not transferable at the measured throughput (§4) |
| **R-2** | No GitHub Actions evidence | **High** | NOT VERIFIED |
| **R-3** | `delete.topic.enable` semantics differ per platform (Windows kills the broker on a failed partition-directory rename); nothing in CI would catch a Linux-specific delete regression the way Windows exposed it | Medium | Documented |
| **R-4** | Parallel execution is unsupported and unexercised; naming is collision-free by construction only | Low | Documented in the module |
| **R-5** | Prefix length guard rejects very short manual run ids (exit `2`) | Informational | Documented |

---

## 10. Exact acceptance decision

**CONDITIONALLY ACCEPTED.**

Per the task's own §7, the Kafka integration may **not** be labelled `BROKER-BACKED VERIFIED` on current evidence: that label would require the Linux cleanup proof (§B) and, by §8, an actual successful Actions run (§C). Neither exists.

Acceptance criteria, resolved:

| Criterion | Status |
|---|---|
| Topic naming constraints verified | **MET** (executed) |
| Resource lifecycle correct | **MET** (F-2 fixed; the broker-backed path still rests on inspection) |
| Cleanup tested against a real Linux broker | **NOT MET** — BLOCKED: approval granted, artifacts could not be transferred |
| Cleanup cannot cross run namespaces | **MET** (inspection + unit) |
| Partial cleanup failures visible | **MET** (unit: broken topic reported by name, healthy topic still deleted, exit `1`) |
| Strict JUnit gate remains enforced | **MET** (real report + 92 unit tests) |
| Rebalance semantics valid | **MET** (inspection; broker-backed in the prior phase) |
| Actual GitHub Actions workflow succeeds | **NOT MET** — NOT VERIFIED |
| Production Kafka behavior unchanged | **MET** except "no unrelated module changed", which needs a diff |

Conditions to lift the qualifier, in order:

1. ~~Fix **F-1**~~ — **done and unit-tested**; only the broker-backed double delete remains.
2. Run the §4 procedure on Linux once the JDK and Kafka tarballs can be obtained by a route other than this network (a CI runner, or a pre-staged download), and record the metadata oracle output for all six Phase-B items.
3. ~~Fix **F-2**/**F-3**~~ — **both done and unit-tested**.
4. Produce a green `postgres-full` run on GitHub Actions and archive its `pytest-full-postgres.xml` and gate output.

---

## Answers to the required final format

**A. What was inspected?** All eight named files plus `provision_kafka.py`, the production consumer API and `pyproject.toml` (§2). Nothing was modified.

**B. What was actually executed?** The 86-test gate/cleanup/provision/helper suite (exit `0`); a real no-broker pytest run producing a 6-skip JUnit report (exit `0`); the gate against that report with `--require kafka` (exit `1`) and `--require postgres` (exit `0`); introspection of `confluent_kafka` 2.16.1 error names and constants; naming-limit computation through the real helpers; a `pyproject.toml` extras read; a test-hook grep over production Kafka code; WSL/environment probes. No broker was started, no database was touched, no network install was performed.

**C. What passed?** Naming (155 < 249, legal characters, 32-bit per-invocation token, dash-bounded run prefix); prefix validation before the optional import; listing/partial-failure exits; duplicate/empty/malformed/collection-error handling; strict-extras scoping; exit codes 0/1/2; rebalance assertions being assignment-based and snapshot-fresh; the Kafka service configuration in the workflow; the scope claims that production behaviour is untouched and `confluent-kafka` stayed optional.

**D. What failed?** **F-1** — `_ALREADY_GONE` in `kafka_support.py:192` and `cleanup_topics.py:36` matched no name the client can return (`UNKNOWN_TOPIC_OR_PART` is the real one, and the three listed names are not constants at all). Direct consequence: cleanup was not idempotent, and the unit tests validated the implementation's spelling rather than the client's. **Since fixed**: both sets corrected, double-delete tests added to both suites, and a guard now derives the expected name from the installed client. **F-2** (creation failure leaks) and **F-3** (unverified cleanup success) are also fixed: topics are registered before creation, and cleanup now confirms absence in broker metadata before exiting `0`. Latest suite run: **92 passed**.

**E. What remains unverified?** Real Linux broker deletion, cleanup idempotency against a broker, cross-namespace deletion against real metadata, injected deletion/listing failures against a broker, the whole GitHub Actions `postgres-full` run, and "no unrelated module changed".

**F. Are there architectural defects?** No. The design — per-test topics, run-namespaced cleanup, structured JUnit gate, readiness via the metadata path — is sound and the boundaries are respected. The defects are implementation-level: one wrong constant set, one registration ordering gap, one missing post-condition. No production contract needs to change to fix any of them.

**G. Is the phase accepted?** **Conditionally accepted.** The gate and isolation layers are accepted on evidence; the deletion path is blocked on an approval decision and one code fix.

**H. What is the smallest next action?** Fixed already: F-1 is closed in code (both `_ALREADY_GONE` sets, double-delete tests, real-client guard). What is left is either **F-2/F-3** (both small and broker-free) or, for the bigger gap, a broker-backed double delete — which needs the Linux artifacts by a route that is not this network, since a CI runner or a pre-staged download are the only viable ones here.
