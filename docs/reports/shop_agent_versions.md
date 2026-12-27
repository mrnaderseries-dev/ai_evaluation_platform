# Shop agent: one server for both agent versions

Date: 2026-12-27. Code: `examples/shop_agent/`. No Git command was run, no real provider was called and no key was read.

**Result:** one running server can serve v1 and v2. The `agent_version` in each request selects the instructions, and a version that is not listed is refused before the model is called. Concurrent requests did not mix.

## 1. Know first

1. **List exactly what the platform sends.** It sends the version name from the plan (`from_version`, `to_version`). If a plan has no name, it sends the version **id** instead. Such a request is refused with HTTP 422, and the message shows the value received. Then list that value.
2. **`--max-requests` is one limit for the whole server.** Both versions use it up together. Set it for the sum of both.
3. **`evaluate` always sends agent version `1.0.0`.** On a server with a mapping it can only test the instructions listed for `1.0.0`. To compare v1 and v2 with `evaluate`, use `--instructions` as before.
4. **`shop-agent:v2` is rebuilt.** Its id is now `008631a48d5b`, so the id in earlier notes no longer applies. `shop-agent:latest` is unchanged.

## 2. Use

```
python -m shop_agent.server --instructions-for 1.0.0=v1 --instructions-for 2.0.0=v2
```

In the `docker run` command of `shop_agent_v2.md`, replace `--instructions v1` with these two options. Everything else stays the same.

```
shop agent listening on http://127.0.0.1:8765/invoke
agent version '1.0.0': instructions v1 sha256=a89f62f7...
agent version '2.0.0': instructions v2 sha256=ee2db3b0...
```

The line with `listening on` is now the first line in both modes. The hashes are shortened here only.

## 3. Behavior

| Situation | Result |
|---|---|
| Listed `agent_version` | Its instructions are used |
| Unlisted `agent_version` | HTTP 422 `UNKNOWN_AGENT_VERSION` with the listed versions. No model call and no run folder. The platform does not repeat a 422 |
| Difference in spaces or capitals | Unlisted. The comparison is exact |
| `--instructions` and `--instructions-for` together | The server does not start |
| Version listed twice, empty, or with unknown instructions | The server does not start |
| `--instructions`, or neither option | As before: every `agent_version` gets the same instructions |

`VERSION` may contain `=`. The last one separates it from `v1` or `v2`.

**`GET /instructions`** is unchanged in the old mode. In the new mode it answers:

```
{"agent_versions": {"1.0.0": {"version": "v1", "sha256": "..."}, "2.0.0": {"version": "v2", "sha256": "..."}}}
```

**Record of each run:** `runs/run-.../attempt-0001/instructions.json` holds `agent_version`, `version` and `sha256`, in both modes. It is written before the model is called, so failed runs have it too. A repeated request makes a new attempt with its own record. Runs from before this change have no record.

**`evaluate`:** if the mapping lists `1.0.0`, it writes those instructions to its output, as in the old mode. If not, it stops before the first question and says how to start the agent. It also stops if the entry changes during the evaluation.

**`compare`:** refuses a file whose `instructions` do not name exactly one version and its hash, for example a whole mapping. A file with no instructions, from the old image, still gives the warning `UNKNOWN`.

## 4. Proof that concurrent requests do not mix

Six requests run at the same time, three per version. The fake provider holds each turn until all six have arrived, so they overlap at every turn. Every run cancels the same order, so a shared database would make the later ones fail.

- All 18 requests that reached the provider carry the marker of one run only. The v2 sentence is in every v2 request and in no v1 request.
- Six different databases, each with exactly the expected change.
- Each answer, event list and `instructions.json` belongs to its own run.

## 5. Verification

| Check | Label |
|---|---|
| Whole example suite after the last code change, in two parts: 477 tests, 45 of them new | TESTED AND PASSED |
| 13 deliberate faults in scratch copies, and one copy without a fault | TESTED AND PASSED |
| `listening on` is the first line of the real process, in both modes | TESTED AND PASSED |
| Image `shop-agent:v2` behind the guard with a mapping: six concurrent runs from the platform's own HTTP client, and the refusal of an unlisted version | TESTED AND PASSED |
| Same image: hard set with `evaluate`, on a mapping and with `--instructions v2` | TESTED AND PASSED |
| A real model | NOT TESTED, as asked |
| A full evaluation plan of the platform against this server | NOT TESTED |

The container checks used the scripted model, which does not read the instructions. They show that the right version is selected and recorded, not that v2 has an effect.

| Fault | Failing tests |
|---|---|
| An unlisted version falls back to v1 | 8 |
| The run always uses v1 | 2 |
| Both options together are allowed | 2 |
| The version line comes before `listening on` | 3 |
| The chosen version is shared between requests | 1 |
| All runs share one database | 2 |
| The record always names v1 | 4 |
| The refusal has a status that the platform repeats | 9 |
| A version given twice is accepted | 2 |
| `evaluate` goes on without knowing the version | 4 |
| `compare` accepts a file with a whole mapping | 8 |
| Spaces around the version are ignored | 2 |
| The record is written only after the model has answered | 1 |

## 6. Files

Changed in `examples/shop_agent/shop_agent/`: `server.py`, `runs.py`, `evaluate.py`, `compare.py`. New: `tests/test_agent_versions.py`. No existing test was changed.

My containers and network, all named `aep-shop-`, are removed. Port 8765 was not used.
