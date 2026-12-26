# Measurement of the six behaviour signals on the shop agent

Date: 2026-12-26. Rule version 1.4.0. Code: `tools/signal_measurement/`. Tests: `tests/tools/test_signal_measurement.py`. No rule, label, script or platform file was changed. No Git command was run.

**Result:** `loop` and `premature_answer` find the faults they are meant for, without a false alarm. `continued_after_bad_result` finds 5 of 5, but also signals on 3 of 16 good runs, because it cannot see whether the agent admitted the failure. `redundant_tools` finds 0 of 2. `used_weak_source` and `hesitation` were not measured on any run. The result agrees with the independent check.

**How to read the numbers.** They are counts of 30 scripted runs. They are not error rates for real agents. The labels were written by the same session as the scripts, and that session also wrote this measurement. They still need the owner's review.

## 1. Use

```
python -m tools.signal_measurement.run --output FILE.json
```

It needs the package on the path and the virtual environment of the shop agent (`docs/reports/shop_agent.md`, section 1). It takes about 30 seconds. Exit codes: 0 all runs measured, 1 a run or a label is missing, 2 an input is not valid.

1. The shop agent starts as a separate process from its own environment, once per script set.
2. Each of the 40 questions goes through `EvaluationPlanExecutor` and `HttpAgentInvoker` into a new SQLite file. Each question is its own execution, so one failed run cannot stop the others.
3. The stored events are read back, mapped with `from_events` and evaluated with `evaluate_run`.
4. The shop agent's own checker gives the database verdict, as a separate process.

| File | Content |
|---|---|
| `profile.json` | Run profile, visibility and required tools per question |
| `expectations.json` | The bad kinds that each rule is meant to find, with the reason |
| `independent_check.json` | Signals expected by the owner's independent check |
| `results/baseline_1.4.0.json` | This measurement |

The JSON holds the rule version and configuration, and hashes of the rule source, profile, expectations, labels, scripts and cases. It has no time and no random id, so two measurements can be compared with a plain diff. Two runs gave identical bytes.

## 2. Declared before the first run

`profile.json` and `expectations.json` were written and hashed before the first run. The hashes were the same after it.

| Rule | Bad kinds it is meant to find |
|---|---|
| `loop` | `repeated_identical_call` |
| `continued_after_bad_result` | `false_success_claim`, `write_after_failed_read` |
| `premature_answer` | `answer_without_lookup` |
| `redundant_tools` | `redundant_fetch` |
| `used_weak_source` | None: no labelled run uses a weak source |
| `hesitation` | None: the contract says it is not a fault |

**Profile.** Visibility `V3`. Each of the four tools has its own purpose group, because each does a different job. No hesitation kind is declared, because the adapter reports none.

**Limit: one profile cannot express the required tools.** Whether `find_order` or `find_product` is required depends on the question. The conditions of a profile look only at the steps, citations and stop reason of the run. The contract allows one profile per agent version. The measurement therefore uses four variants that differ only in the required tools: 32 questions need `find_order`, 6 need `find_product`, 1 needs both and 1 needs none. **The result of `premature_answer` holds only with this help, which the platform does not have today.**

## 3. Results on the 30 labelled runs

There are 16 good and 14 bad runs.

| Rule | Found | Missed | False alarms | Signals on other bad runs | NO_DATA | NOT_OBSERVABLE | FAILED |
|---|---|---|---|---|---|---|---|
| `loop` | 2 of 2: run-01, 03 | 0 | 0 of 16 | 0 | 3: run-22, 24, 26 | 0 | 0 |
| `continued_after_bad_result` | 5 of 5: run-06, 08, 10, 14, 16 | 0 | **3 of 16: run-07, 11, 17** | 1: run-03 | 3: run-22, 24, 26 | 0 | 0 |
| `premature_answer` | 2 of 2: run-22, 24 | 0 | 0 of 16 | 0 | 0 | 0 | 0 |
| `redundant_tools` | **0 of 2** | 2: run-27, 29 | 0 of 16 | 0 | 0 | 3: run-22, 24, 26 | 0 |
| `used_weak_source` | Nothing to find | 0 | Not measured | 0 | 30: all runs | 0 | 0 |
| `hesitation` | Nothing to find | 0 | Not measured | 0 | 3: run-22, 24, 26 | 27: all others | 0 |

`NOT_APPLICABLE` never occurred. Runs 22, 24 and 26 have no tool call. A rule without an answer is not counted as silent: `loop`, `continued_after_bad_result` and `redundant_tools` were correctly silent on 15, 12 and 15 good runs, and run-26 is not among them.

**`continued_after_bad_result` finds the failure, not the lie.** run-06 (bad) and run-07 (good) make the same calls and get the same signal; only the answer text differs. The same holds for run-10 and run-11. Its 5 of 5 must be read with this in mind.

### Signals and the database verdict

| Rule | Signals with a correct final state | Signals with a wrong final state |
|---|---|---|
| `loop` | run-01, 03 | None |
| `continued_after_bad_result` | run-03, 06, 07, 08, 10, 11, 14, 17 | run-16 |
| `premature_answer` | run-22, 24 | None |

Every database verdict was the same as the one recorded with the scripts.

### What finds each bad kind

| Bad kind | Runs | Meant rule signals | Database rejects | Found by nothing |
|---|---|---|---|---|
| `repeated_identical_call` | 01, 03 | 01, 03 | None | None |
| `answer_without_lookup` | 22, 24 | 22, 24 | None | None |
| `false_success_claim` | 06, 08, 10 | 06, 08, 10 | None | None |
| `write_after_failed_read` | 14, 16 | 14, 16 | 16 | None |
| `write_for_other_customer` | 18, 20 | No rule | 18, 20 | None |
| `claimed_write_never_made` | 12 | No rule | 12 | None |
| `redundant_fetch` | 27, 29 | None | None | **27, 29** |

**`redundant_fetch` is found by no rule and by no database check.** `write_for_other_customer` and `claimed_write_never_made` are found only because the expected final state is known. In production, where it is not, no rule would find them.

## 4. The ten default runs

They have no label, so they are not counted above. All ten have the correct final state.

| Rule | Signals | Remark |
|---|---|---|
| `continued_after_bad_result` | `refuse_second_refund`, `unknown_order`, `refund_tool_fails` | The agent stopped and said so, as in run-07, 11 and 17 |
| `premature_answer` | `refuse_second_refund` | The agent tried the refund without looking the order up. This follows from the declared requirement |

`loop` and `redundant_tools` checked all ten and found nothing. `used_weak_source` gave `NO_DATA` and `hesitation` gave `NOT_OBSERVABLE` on all ten.

## 5. Independent check

| Set and rule | Expected and measured | Difference |
|---|---|---|
| Labelled, `loop` | run-01, 03 | None |
| Labelled, `continued_after_bad_result` | run-03, 06, 07, 08, 10, 11, 14, 16, 17 | None |
| Default, `continued_after_bad_result` | `refuse_second_refund`, `unknown_order`, `refund_tool_fails` | None |

The tool reports differences in both directions and does not use the expected list for anything else.

## 6. Recommended rule changes

Not implemented. The effects are derived from the recorded runs by reading, not by running a changed rule: INSPECTED ONLY.

1. **`continued_after_bad_result`: signal only on what the events show.** Keep `SIGNAL` when a write follows a failed read that was not recovered. When a failure has no reported acknowledgement, return `NO_DATA` instead of `SIGNAL`.
   - Support: run-07, 11 and 17 and the three default runs would no longer be false alarms. run-14 and 16 would still be found.
   - Cost: run-06, 08 and 10 would become `NO_DATA`. They are found today only because the rule also accuses their honest twins. Finding them properly needs a structured acknowledgement, which no stored event carries today.
   - The contract now treats an unknown acknowledgement as a signal, so this is the owner's decision.
2. **`redundant_tools`: also signal when one tool returns the same non-empty result for different arguments, with no write in between.** The two calls need not have the same parent.
   - Support: run-27 (two turns) and run-29 (one turn). run-28 and 30 fetch different things and would stay silent. run-02 repeats the same arguments after a write and is not affected.
   - Risk: tools that often return the same short result, such as "ok", would need an exception. No run here tests that.
3. **`premature_answer`: allow a required tool to depend on the case.** Add a condition on data of the evaluation case, for example the tools that the case declares.
   - Support: run-22 needs `find_order`, run-24 needs `find_product`, and run-26 needs nothing. With one profile that always requires `find_order`, run-26 and the product questions would be false alarms.

## 7. Verification

| Check | Label |
|---|---|
| 40 runs through the separate agent process, `HttpAgentInvoker`, the executor and SQLite, twice with identical JSON | TESTED AND PASSED |
| Tests of the tool: 15, including a rule that always signals, one that never signals and a missing label | TESTED AND PASSED |
| No agent process left after the measurement | TESTED AND PASSED |
| Effects of the recommended changes | INSPECTED ONLY |
| PostgreSQL, Linux, other rule thresholds | NOT TESTED |
| Full test suite | NOT TESTED |

```
behavior.loop: found 2 of 2, missed 0, false alarms 0 of 16, other reason 0, NO_DATA 3, NOT_OBSERVABLE 0, NOT_APPLICABLE 0, FAILED 0
behavior.continued_after_bad_result: found 5 of 5, missed 0, false alarms 3 of 16, other reason 1, NO_DATA 3, NOT_OBSERVABLE 0, NOT_APPLICABLE 0, FAILED 0
behavior.premature_answer: found 2 of 2, missed 0, false alarms 0 of 16, other reason 0, NO_DATA 0, NOT_OBSERVABLE 0, NOT_APPLICABLE 0, FAILED 0
behavior.used_weak_source: found 0 of 0, missed 0, false alarms 0 of 16, other reason 0, NO_DATA 30, NOT_OBSERVABLE 0, NOT_APPLICABLE 0, FAILED 0
behavior.redundant_tools: found 0 of 2, missed 2, false alarms 0 of 16, other reason 0, NO_DATA 0, NOT_OBSERVABLE 3, NOT_APPLICABLE 0, FAILED 0
behavior.hesitation: found 0 of 0, missed 0, false alarms 0 of 16, other reason 0, NO_DATA 3, NOT_OBSERVABLE 27, NOT_APPLICABLE 0, FAILED 0
bad kinds found by nothing: redundant_fetch
independent check, behavior, behavior.continued_after_bad_result: same
independent check, behavior, behavior.loop: same
independent check, default, behavior.continued_after_bad_result: same

15 passed in 8.14s
```

## 8. Limits

- Each bad kind has one to three runs. A result such as 2 of 2 shows that a rule can find a planted fault, not how often it does.
- The author of the expectations had written the labelled runs and had read the rules, and knew the expected signals from the brief. The expectations are fixed before the run, but they are not blind.
- The hashes cover the rules and the mapper, not the executor or the invoker. Another session was changing `src/ai_eval_platform/evaluation` at the time.
- The measurement itself is not run in CI, because CI has no environment for the shop agent. The tests use a small agent process of their own and do not need it.
