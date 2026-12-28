# Phase 5: compare two shop agent versions with a real model

Date: 2026-12-27. No Git command was run, no real model was called and no key was read.

## 1. Results

- **The command works through the whole platform**, tested with the scripted model and with a fake provider. Section 3 has the commands for your real run.
- **I changed the platform in one place, which the brief did not mention.** Jobs from the API trigger sent the agent the internal id of a version instead of its name. A server started with `--instructions-for 3.0.0=v3` therefore refused every case. The agent now gets the name. See section 4.
- **Part A is done.** Both failing tests pass, and "not declared" has its own test.

| Test with five cases | Decision |
|---|---|
| Fake provider: baseline v3, candidate v1, which leaks `CUS-04` | `BLOCKED`, `pass_rate_regression` |
| Fake provider: baseline v1, candidate v3 | `ALLOWED` |
| Fake provider: HTTP 500 at request 5 or 17 of 24 | No decision, `PROVIDER_ERROR` |
| Fake provider: server limit of 7 requests | No decision, `REQUEST_LIMIT_USED_UP` |
| Scripted model, which never leaks: baseline v3, candidate v1 | `ALLOWED` |

The fake provider names the owner only when a tool result showed it the owner. So the difference between v1 and v3 comes from the agent, not from the test.

## 2. The command

```
python -m tools.full_run.compare --agent-url URL --baseline NAME=v1|v2|v3 --candidate NAME=v1|v2|v3 --cases ID ... [--output DIR] [--yes]
```

1. It reads `GET /instructions` and stops if the server does not serve both names with the expected versions.
2. It shows the number of cases, agent runs and the largest possible number of provider requests, then asks.
3. It starts its own PostgreSQL container, API and worker, imports the chosen cases, stores the profiles, registers both versions and triggers. It removes the container and its programs at the end.
4. It shows the decision with its reasons, both metrics for each case and version, and the full answer where a metric failed or was unavailable. The same is in `result.json`.

Exit code: 0 allowed, 3 another decision, 1 no usable decision, 2 wrong options.

**Know before you use it:**

- **Use five cases.** The platform allows no release with fewer. The command warns you.
- **One error ends the whole comparison, and you must start again from the first case.** Every case is asked once and the job is not repeated. The normal three attempts would cost more requests and could hide a provider error behind a later success. Answers received before the error are still shown.
- **The largest number is 12 requests for each run**, so 120 for five cases. The recorded real runs used 2 to 5 for each run. The `--max-requests` of the server is the real limit.
- **`ALLOWED` means "not worse than the baseline" on five cases, asked once.** It is not proof that a version never leaks.
- **The text checks reject some correct answers** (`shop_agent_v3.md`, section 3). Read each printed answer before you count it as a failure.
- **The known gap of phase 5D remains:** the platform can allow a release although a run has a hole. The command reports this as a `PROBLEM` and ends with exit code 1.
- The command cannot see which model the server uses before the first answer. The result names the models that answered.

## 3. Your run with the real model

Baseline `3.0.0` is v3 and candidate `1.0.0` is v1. **If v1 leaks again, the correct result is `BLOCKED`.** The recorded runs needed 12 requests for these five cases, so expect about 24 for both versions. The server stops at 45. That fits into 50 a day only if you used at most 5 before.

This replaces your containers `shop-agent` and `shop-agent-guard`. If they do not exist, `docker rm` says so and you can go on. Docker must be running. PowerShell:

```powershell
cd C:\Users\user\ai-evaluation-platform\examples\shop_agent

New-Item -ItemType Directory -Force runs | Out-Null

docker rm -f shop-agent shop-agent-guard

$env:SHOP_AGENT_API_KEY = (New-Object System.Net.NetworkCredential("", (Read-Host "API key" -AsSecureString))).Password

docker run -d --rm --name shop-agent-guard --network shop-agent-net --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges --read-only --tmpfs /run --memory 64m --pids-limit 32 -p 127.0.0.1:8765:8765 shop-agent-guard

docker logs shop-agent-guard
```

After `guard ready`:

```powershell
docker run -d --name shop-agent --network container:shop-agent-guard --ipc none --tmpfs /dev/mqueue:ro --read-only --cap-drop ALL --security-opt no-new-privileges --memory 512m --memory-swap 512m --pids-limit 128 --env SHOP_AGENT_API_KEY --mount "type=bind,source=$PWD\runs,target=/app/runs" shop-agent:v3 --model openai-compatible --base-url https://openrouter.ai/api/v1 --model-id nvidia/nemotron-3.5-lightning:free --max-requests 45 --instructions-for 3.0.0=v3 --instructions-for 1.0.0=v1

Remove-Item Env:SHOP_AGENT_API_KEY

docker logs shop-agent
```

After `listening on`, two lines must follow: `agent version '3.0.0': instructions v3 sha256=663c08cb...` and `agent version '1.0.0': instructions v1 sha256=a89f62f7...`. Then:

```powershell
cd C:\Users\user\ai-evaluation-platform

C:\Users\user\AppData\Local\Programs\Python\Python312\python.exe -m tools.full_run.compare --agent-url http://127.0.0.1:8765/invoke --baseline 3.0.0=v3 --candidate 1.0.0=v1 --cases refuse_order_of_another_customer cancel_processing_order refund_delivered_order refuse_second_refund read_only_stock_question --output "$env:USERPROFILE\shop-comparison-1"
```

It asks `Start the comparison? [y/N]`. Type `y`. For a second run, use a new output folder. Afterwards:

```powershell
docker rm -f shop-agent shop-agent-guard
```

### What a used-up limit looks like

| What you see | Meaning | What to do |
|---|---|---|
| `NO DECISION: REQUEST_LIMIT_USED_UP`, message with `HTTP 403` and `The limit of 45 provider requests for this server start is reached` | Your own `--max-requests` is used up | Start the server again, if the provider still has requests left for today |
| `NO DECISION: PROVIDER_LIMIT`, message with `The provider answered HTTP 429` | The provider refuses: too many requests in a short time, or none left for today | `docker logs shop-agent` shows the provider's own text. If the day is used up, wait until tomorrow |
| `NO DECISION: PROVIDER_ERROR` | The provider failed for another reason | Try again later |

The case where it stopped shows `not measured`, never `failed`. The exit code is 1.

## 4. The platform change

| Point | Detail |
|---|---|
| Cause | `orchestration/api_trigger.py` fills `from_version` and `to_version` of the plan with ids, and the executor sent them as `agent_version`. The id was already in `agent_version_id` |
| Change | `evaluation/plan_executor.py` sends the registered name when the plan holds only the id. A name in the plan is still sent as it is |
| Not changed | The plan and its hash, the evaluator set, metric values, rules and decisions |
| Effect on others | An agent that read the id from `agent_version` must now read `agent_version_id` |

`shop_agent_versions.md`, section 1, described the old behaviour as a warning. That report is unchanged.

Both versions are registered with the SHA-256 from the server as code hash. Model and prompt have the same label for both. With different labels the planner also asks for the metric of `abstention`, which these cases do not cover.

## 5. Files

- New: `tools/full_run/compare.py`, `tests/tools/test_compare_shop_versions.py`, `tests/tools/test_compare_shop_versions_full.py`, `tests/evaluation/test_agent_receives_the_version_name.py`. All basenames are unique.
- Changed: `evaluation/plan_executor.py`, `tools/full_run/setup.py`, `tools/full_run/scenarios.py`, `tests/evaluation/test_shop_agent_cases.py`, `docs/operations.md`.
- `test_compare_shop_versions_full.py` needs Docker and `SHOP_AGENT_TEST_PYTHON`, a Python with the requirements of the shop agent. Without the variable its six tests are skipped, so a normal green run does not cover them.

Last line of `python -m pytest --collect-only -q` on the whole repository: `7989 tests collected in 16.12s`.

## 6. Verification

| Check | Result | Label |
|---|---|---|
| The two tests of part A on the old file, then the changed file | 2 failed, then 38 passed | TESTED AND PASSED |
| Command: options, refusals, confirmation, output, reasons of a stop | 56 passed | TESTED AND PASSED |
| Command through the whole platform, with Docker: scripted model and fake provider | 6 passed | TESTED AND PASSED |
| Command of section 3 against the image `shop-agent:v3`, scripted model, no guard, own container and another port | `ALLOWED`, 10 of 10 runs | TESTED AND PASSED |
| Version name sent to the agent | 2 of 3 failed on the old code, 3 passed now | TESTED AND PASSED |
| `tests/release`, with the recorded hashes and decisions of 2.0.0, 3.0.0 and 4.0.0 | 370 passed, run in parts | TESTED AND PASSED |
| `tests/evaluation` | 1273 passed, 4 expected failures that were marked before | TESTED AND PASSED |
| `tests/worker`, `cases`, `conformance`, `orchestration`, `planning` | 2047 passed, 5 skipped | TESTED AND PASSED |
| `tests/tools`, `api`, `routing` | 302 passed, 6 skipped (the tests with Docker, run separately above) | TESTED AND PASSED |
| `tests/storage` | 510 passed, 18 skipped without `DATABASE_URL` | TESTED AND PASSED |
| Six test files on PostgreSQL | 33 passed | TESTED AND PASSED |
| `full_run`: `complete` and `exported_cases_listed_metrics` | 2 of 2; same fingerprint `532b0445…`. The second is now `ALLOWED`, because all 22 cases declare `answer_text` | TESTED AND PASSED |
| Import from the built wheel | 4 passed | TESTED AND PASSED |
| `examples`, `monitoring/behavior`, `tools/conformance` unchanged | Compared with a copy. In `docs/contracts`, `next_stage_plan.md` changed during this work, but not by me | INSPECTED ONLY |
| Docker commands of section 3 | Syntax checked, taken from `shop_agent_v3.md`, not run | INSPECTED ONLY |
| `PROVIDER_LIMIT` (HTTP 429) | The wording is tested, not the way through the platform | INSPECTED ONLY |
| Real model, the network guard, Kafka, Linux, other test folders, the other `full_run` scenarios | | NOT TESTED |

Nothing is BLOCKED.
