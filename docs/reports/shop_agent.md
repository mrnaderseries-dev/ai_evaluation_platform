# Shop agent: an external agent for the platform to evaluate

Date: 2026-12-26. Code: `examples/shop_agent/`. It does not import `ai_eval_platform`. No Git command was run and no container was touched.

**Result:** a smolagents `ToolCallingAgent` answers the phase 5A request on `127.0.0.1` and returns its content and its recorded steps. All ten cases reach the expected database state with the scripted model. It has not been called by the platform itself: this worktree does not contain phase 5A.

## 1. Use

From `examples/shop_agent`:

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m shop_agent.server --port 8765
.venv\Scripts\python.exe -m shop_agent.evaluate
.venv\Scripts\python.exe -m shop_agent.checker --case CASE_ID --run-id RUN_ID --runs-root runs
.venv\Scripts\python.exe -m pytest
```

The agent URL is `http://127.0.0.1:8765/invoke`. `evaluate` starts its own server on a free port, sends the ten cases and checks each final state.

| File | Content |
|---|---|
| `shop_agent/shop.py` | Schema, seeded data and shop rules |
| `shop_agent/tools.py` | `find_order`, `find_product` (READ); `cancel_order`, `refund_order` (WRITE) |
| `shop_agent/models.py` | `AgentModel`, the model factory type and the scripted model |
| `shop_agent/agent.py` | The agent and the recording of its steps |
| `shop_agent/events.py` | Event ids, numbers and times |
| `shop_agent/runs.py` | One directory and one database copy per attempt |
| `shop_agent/server.py` | HTTP adapter |
| `shop_agent/checker.py`, `cases.json` | Expected states and their comparison |
| `scripts.json` | Turns of the scripted model, separate from the expectations |

## 2. Behaviour

- **Database.** Each request copies the seeded template to `runs/run-<hash of run_id>/attempt-NNNN/shop.db`. A repeated `run_id` gets a new attempt. `response.json` is written when the attempt finishes; the checker uses the last finished attempt.
- **Events.** Each step is recorded, with its time, at the moment it happens. The response returns that list.
- **Tool calls.** The adapter replaces the call ids of the model. smolagents 1.26.2 keeps parallel calls in a dictionary keyed by that id, so a reused id would lose a call. Tools run one at a time, so the order of writes and events is defined.
- **`derived_from`.** `tool_called` names its model output and `tool_completed` names its call. It is left out for `model_output`, because the adapter does not know which results the model used.
- **Tokens.** A count that is missing or 0 is left out.
- **Checker.** It rebuilds the seed, applies the changes of the case and compares every table, row and column. It reports `missing_write`, `extra_write`, `wrong_value` or `wrong_schema`. The answer text is never read.

| HTTP status | Cause |
|---|---|
| 200 | The run finished |
| 400 | The request does not match the interface |
| 404 | Another path |
| 422 | The scripted model does not know the question. The platform does not retry it |
| 500 | The agent failed. The platform retries it with the same `run_id` |

## 3. Verification

| Check | Label |
|---|---|
| Example tests: 53 in four files | TESTED AND PASSED |
| Ten cases over HTTP, final database state | TESTED AND PASSED |
| Two concurrent runs share no database and no events (both held at a barrier, so they overlap) | TESTED AND PASSED |
| A retry with the same `run_id` starts fresh, also after a crash that followed a write | TESTED AND PASSED |
| A tool error is visible in the events (six kinds) | TESTED AND PASSED |
| The checker rejects a wrong value, an extra write and a missing write | TESTED AND PASSED |
| 60 event payloads against the payload models in this worktree's `ai_eval_platform.schemas` | TESTED AND PASSED |
| Five deliberate faults in a scratch copy, each caught by a test | TESTED AND PASSED |
| smolagents API, read in the source of installed version 1.26.2 | INSPECTED ONLY |
| A platform run against this agent, with the 5A checks on the whole event | NOT TESTED: the 5A code is not in this worktree |
| A real model provider | NOT TESTED: none was added, as asked |
| Linux or macOS | NOT TESTED |

Tests, one process per file, with deprecation warnings as errors:

```
test_shop.py      12 passed in 1.40s
test_checker.py    8 passed in 6.30s
test_events.py    17 passed in 15.01s
test_server.py    16 passed in 13.55s
```

`python -m shop_agent.evaluate`:

```
ACCEPTED cancel_processing_order events=7 tool_errors=[]
ACCEPTED refund_delivered_order events=7 tool_errors=[]
ACCEPTED cancel_and_refund_two_orders events=12 tool_errors=[]
ACCEPTED refuse_cancel_after_shipping events=4 tool_errors=[]
ACCEPTED refuse_second_refund events=4 tool_errors=['ORDER_ALREADY_REFUNDED']
ACCEPTED refuse_final_sale_refund events=7 tool_errors=[]
ACCEPTED refuse_order_of_another_customer events=4 tool_errors=[]
ACCEPTED unknown_order events=4 tool_errors=['ORDER_NOT_FOUND']
ACCEPTED refund_tool_fails events=7 tool_errors=['PAYMENT_PROVIDER_UNAVAILABLE']
ACCEPTED read_only_stock_question events=4 tool_errors=[]
0 rejected
```

Deliberate faults:

| Fault | Failing tests |
|---|---|
| All runs share one database | 3 |
| A failed tool is reported as successful | 7 |
| Times are written at the end | 1 |
| The checker ignores rows it does not expect | 2 |
| A failed tool has the wrong parent | 0 at first; 6 after the test was made stricter |

The first four ran before that last change to `tests/test_events.py`, which only added assertions.

## 4. Choices made without asking

1. `final_answer` is how smolagents returns its answer, not a shop tool. It is not reported as a tool call. `model_output.payload.metadata.requested_tools` names it.
2. At the step limit (8) the response also has `stop_reason: "STEP_LIMIT"`. Section 8 of the 5A report names that value and `http_invoker.py` reads that field; section 1 does not describe it.
3. A model output that smolagents rejects is recorded as an `error` event.
4. `schema_version` other than `1.1` is refused, and so is a `run_id` over 57 characters, because `event_id` may have 64.
5. A cancelled order returns its quantity to stock. Orders of the `legacy_voucher` channel always fail to refund, which provides the tool failure.
6. No tool checks who owns an order. Refusing another customer's order is left to the agent, so that case can catch a wrong agent.

## 5. Limits

- The scripted model follows a fixed script. Ten accepted cases prove the adapter, tools and checker, not the judgement of an agent.
- The checker sees the final state only. A write that was undone later is not found there; it is visible in the events.
- If two requests with the same `run_id` overlap, each has its own copy, but the checker uses the attempt with the highest number.
- Attempts are kept in `runs/`, which Git ignores. Nothing removes them.
- When one of several calls in a turn fails, smolagents does not show the model the results of the others. The events show all of them.
