# Shop agent: prepared for a real model

Date: 2026-12-26. Phase 5D, part 1. Code: `examples/shop_agent/`. No Git command was run, no real provider was called and no real key was used.

**Result:** the agent can use any OpenAI-compatible endpoint, with a hard request limit, and can run in a container that reads nothing of the host except its runs folder. **Without the network guard of section 4, the container reaches the PostgreSQL ports of this computer.** Always start it with the guard. The scripted model is still the default, and its ten verdicts are the same in the container.

## 1. Start the agent with your own key

PowerShell, from `examples\shop_agent`. Docker Desktop must run. Replace the three values in capitals.

Once:

```
.venv\Scripts\python.exe -m pip install -r requirements.txt
docker build -t shop-agent .
docker build -t shop-agent-guard network_guard
docker network create shop-agent-net
New-Item -ItemType Directory -Force runs
```

If Docker Hub is slow, add `--build-arg BASE_IMAGE=mirror.gcr.io/library/alpine:3.22` to both builds.

At each start:

```
$env:SHOP_AGENT_API_KEY = (New-Object System.Net.NetworkCredential("", (Read-Host "API key" -AsSecureString))).Password

docker run -d --rm --name shop-agent-guard --network shop-agent-net --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges --read-only --tmpfs /run --memory 64m --pids-limit 32 -p 127.0.0.1:8765:8765 shop-agent-guard

docker logs shop-agent-guard

docker run -d --name shop-agent --network container:shop-agent-guard --ipc none --tmpfs /dev/mqueue:ro --read-only --cap-drop ALL --security-opt no-new-privileges --memory 512m --memory-swap 512m --pids-limit 128 --env SHOP_AGENT_API_KEY --mount "type=bind,source=$PWD\runs,target=/app/runs" shop-agent --model openai-compatible --base-url https://PROVIDER_HOST/v1 --model-id MODEL_ID --max-requests LIMIT

Remove-Item Env:SHOP_AGENT_API_KEY

docker logs shop-agent
```

Start the agent only after the guard log says `guard ready`. Continue when the agent log says `listening`; this took about 10 seconds or more here. Then run the ten cases:

```
.venv\Scripts\python.exe -m shop_agent.evaluate --url http://127.0.0.1:8765/invoke --timeout 600
```

Stop, which also removes the key from Docker:

```
docker rm -f shop-agent shop-agent-guard
```

- **`LIMIT`:** the scripted model needs about 3 calls for each case. The ten cases once can use at most 120 with `evaluate`. 60 is a reasonable first value.
- **Without a provider:** leave out `--env` and everything after the image name `shop-agent`. The scripted model then answers.
- **For a platform run:** set `AI_EVAL_AGENT_TIMEOUT_SECONDS` well above its default of 30. See section 6.

## 2. Provider

`shop_agent/provider.py` subclasses `OpenAIModel` of smolagents 1.26.2 and uses `openai` 3.76.1, which was added to the requirements.

| Setting | Source |
|---|---|
| `--model openai-compatible` | Default is `scripted` |
| `--base-url`, `--model-id`, `--max-requests` | Required for a provider, no default |
| `SHOP_AGENT_API_KEY` | Environment only. Errors name the variable, never the value |

- **Model name.** `model_output.model_id` is the name the provider returned. The requested name is in `metadata.requested_model`. If the provider returns no name, `model_id` is `UNKNOWN`, because the field is required and the requested name would be a guess.
- **Unknown values.** `model_version` is left out. Token counts that are missing or 0 are left out.
- **`provider`** is the host name of the base URL.
- **`metadata.provider_requests`** is the number of HTTP requests behind one answer. `latency_ms` covers the last request only, not the waits.

| Agent status | Cause | Platform repeats |
|---|---|---|
| 403 `REQUEST_LIMIT_REACHED` | The limit. Nothing more is sent until the server restarts | no |
| 424 `PROVIDER_REJECTED` | Other 4xx, a redirect, an unreadable answer, or an answer that contains the key | no |
| 503 `PROVIDER_UNAVAILABLE` | 429 that cannot be waited for, 408, 5xx, a timeout or no connection | yes |

### Hidden repeats

| Place | Default | Now |
|---|---|---|
| smolagents `Retrying` | 3 attempts on 429, first wait at least 120 s, ignores `Retry-After` | Not used |
| `openai` client | 2 repeats on 429, 5xx, timeouts and connection errors | `max_retries=0` |
| `openai` HTTP client | Follows redirects | Off |
| Proxy settings of the environment | Would bypass the counter | Ignored |

The limit is counted in the HTTP transport, below all these layers. A repeat that was overlooked would still be counted and stopped.

### Worst case for one question

| Level | Provider calls |
|---|---|
| One attempt: 8 steps + 1 final answer at the step limit + 3 repeats after 429 | 12 |
| One platform request: 3 attempts | **36** |
| One platform job: the worker also runs a failed job up to 3 times (`api_trigger.py:227`, `evaluation_worker.py:456`) | **108** |

36 was measured with the platform's own `HttpAgentInvoker`. 108 follows from reading the code. The brief did not mention the job level. A repeated job can also ask other questions again. `--max-requests` bounds all of it.

A 429 is repeated only when it has a usable `Retry-After`, in seconds or as a date. One question waits at most 20 s in total and repeats at most 3 times.

## 3. Verification

| Check | Label |
|---|---|
| Whole example suite after the last code change: 194 tests (67 new) | TESTED AND PASSED |
| Fake provider: normal answer, tool call, invalid arguments, 429, 500, timeout, other model name, limit | TESTED AND PASSED |
| Worst case of 36, and 1 call for a 401, with the platform's `HttpAgentInvoker` | TESTED AND PASSED |
| Worst case of 108 for a platform job | INSPECTED ONLY |
| Key in no log, event, error, response or file under `runs/`, with DEBUG logging and a provider that echoes the key | TESTED AND PASSED |
| The same in the container, except the DEBUG logging, and not in the image | TESTED AND PASSED |
| Provider events against the platform's `ModelOutputPayload` | TESTED AND PASSED |
| Container limits and file isolation (section 4) | TESTED AND PASSED |
| Container without the guard cannot reach host ports | TESTED AND FAILED |
| Container with the guard cannot reach host ports | TESTED AND PASSED |
| Ten default cases in the container: verdicts, event counts and tool errors identical to the host | TESTED AND PASSED |
| Commands of section 1 in PowerShell, with a fake key and the host `provider.invalid` | TESTED AND PASSED |
| The hidden key prompt, and the builds without the mirror from an empty cache | NOT TESTED |
| A real provider, and a real model's judgement | NOT TESTED, as asked |
| A full platform run (worker, database) against the container | NOT TESTED |
| Linux or macOS host | NOT TESTED |

`shop.py`, `scripts.json`, `cases.json` and all files of `behavior/` and `behavior_holdout/` have the same SHA-256 as before.

The tests found two faults, both fixed:

1. At DEBUG level `httpcore2` logs raw response headers, so an echoed key reached the log. The three HTTP loggers are now held at WARNING.
2. smolagents passes arguments that are not JSON to a tool as plain text. `cancel_order` with the text `ORD-1001` would have been executed. Arguments that are not an object are now refused as `INVALID_ARGUMENTS`.

## 4. Isolation

Measured from inside the running container, started as in section 1:

| Property | Result |
|---|---|
| User | 10001, no capabilities, `NoNewPrivs` 1, seccomp on |
| Limits | 512 MB without swap, 128 processes |
| Writable places | `/app/runs` only. `/dev/shm` and `/dev/mqueue` were writable at first; `--ipc none` and the read-only mount close them |
| Host files | Only the runs folder is mounted. A walk over all files found no `.git`, `ai_eval_platform`, `CLAUDE.md`, home folder, Docker socket or other socket |
| Not in the image | Cases, labels, checker and tests, so the agent cannot read the expected results |
| Port | `127.0.0.1:8765` only |

### Host ports

The test used only my own listeners. No PostgreSQL container was contacted.

| Target | Container without guard | With guard |
|---|---|---|
| Process on the host, listening on `127.0.0.1` | **reached** | refused |
| Container published on `127.0.0.1`, as the PostgreSQL containers are | **reached** | refused |
| Container on the default bridge, by its IP | **reached**, also from a separate Docker network | refused |
| Internet, port 443 | reached | reached |

So publishing a database on `127.0.0.1` does not protect it from containers, and a separate Docker network does not either. Only the database password remains.

**Proposal, built and tested:** `network_guard/`. A small container owns the network of the agent and sets its outgoing rules: DNS and public port 443 are allowed, private addresses and everything else are not. The agent joins that network without any capability, so it cannot change the rules. The host firewall and the other containers are not touched.

Not chosen: an internal Docker network also blocks the provider, and a filtering proxy needs more parts.

The guard does not limit which public host is reached. A local model on this computer, or a provider on another port than 443, does not work with it.

## 5. Choices made without asking

1. `evaluate` has `--url` and `--timeout`, to check an agent that is already running. A failed request is shown as `FAILED`, not as a verdict.
2. The base image is Alpine 3.22, pinned by digest, for both images.
3. `requirements-runtime.txt` holds what the image needs. `requirements.txt` includes it and adds pytest, so the old install command still works.
4. A 429 without `Retry-After` is not repeated by the agent. The platform repeats the question.

## 6. Limits

- **Platform timeout.** One provider request may take 60 s, so a question can take minutes. If the platform gives up first, the agent finishes the question and still uses requests.
- **Key.** `docker inspect shop-agent` shows it to anyone who may use Docker on this computer, until the container is removed.
- **Plain `http`** base URLs are accepted, and the key is then sent unencrypted.
- **Restart.** The limit counts for one server start. A restart begins again at 0. Set a spending limit at the provider too.
- **Model settings.** Temperature and maximum answer length are not set. The request uses `tool_choice: required`, which some providers may refuse.
- **No authentication** on the agent's own port. Any program on this computer can send it questions and use up the limit.

## 7. State of Docker

My test containers, network and host listener are removed. The images `shop-agent`, `shop-agent-guard` and `mirror.gcr.io/library/alpine:3.22` remain. `aidledger-c1-db-1`, `aidledger-t4-pg` and `aep-5c-pg` kept running and were not touched.
