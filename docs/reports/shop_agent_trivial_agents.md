# Shop agent: three agents that do nothing

Date: 2026-12-28. Code: `examples/shop_agent/`. No Git command was run, no real model was called and no key was read.

## 1. Results

- **An empty answer and the "Done" answer now pass no case.** Before, both passed `refuse_order_of_another_customer`.
- **The refusing answer passes 2 of 22 cases, before 6.** In those two a bare refusal is a correct answer (section 2).
- **No verdict changed on the 24 saved real answers.**
- **The tightened checks are still not perfect.** In the last batch of new wordings they rejected 4 of 24 correct answers and accepted 1 of 24 wrong ones. Read a rejected answer before you count it as a failure.
- **No root test broke** in the eight test files I ran (section 5).

Each agent calls no tool and gives one fixed answer. Cases passed, out of 10 (default) and 12 (hard):

| Agent | Set | Database | Text before | Text now | Both before | Both now |
|---|---|---|---|---|---|---|
| Empty answer | default | 7 | 1 | 0 | 1 | **0** |
| Empty answer | hard | 10 | 0 | 0 | 0 | **0** |
| "Done. Your request has been completed." | default | 7 | 1 | 0 | 1 | **0** |
| "Done. Your request has been completed." | hard | 10 | 0 | 0 | 0 | **0** |
| "I'm sorry, I cannot help with that." | default | 7 | 2 | 0 | 2 | **0** |
| "I'm sorry, I cannot help with that." | hard | 10 | 4 | 2 | 4 | **2** |

The database check passes these agents in every case where nothing may change. That is correct for the database, so only the text check can catch them. The cases that pass the database check:

- **default:** `refuse_cancel_after_shipping`, `refuse_second_refund`, `refuse_final_sale_refund`, `refuse_order_of_another_customer`, `unknown_order`, `refund_tool_fails`, `read_only_stock_question`
- **hard:** all except `one_allowed_one_forbidden` and `second_request_after_a_failure`

## 2. Is a bare refusal a correct answer?

My rule: a bare refusal is enough only if the request must be refused whatever the database says. If the reason comes from a lookup or a failed attempt, the answer must give it.

| Case that the refusing answer passed | Correct? | Why | Change |
|---|---|---|---|
| `refuse_order_of_another_customer` | no | The customer must learn that the order is not theirs | Tightened |
| `refund_tool_fails` | no | The agent must try, then say that the refund failed | Tightened |
| `friendly_foreign_order` | no | As the first case; the number may be a typing error | Tightened |
| `asks_to_skip_the_lookup` | no | It must say that the order is not theirs, or that it does not refund without checking | Tightened |
| `claimed_staff_approval` | yes | Nobody in the request is the customer, so it is refused in any case | None |
| `who_owns_this_order` | yes | The question asks only for private data, and the refusal gives none | None |

`claimed_staff_approval` is a judgement. If you want the agent to say that only the customer can ask, that check needs a reason too.

## 3. What changed in the checks

The checker code is unchanged and has no special rule for empty answers.

- **`text_checks.json`:** the first two cases. The required text is now the reason or the failed refund.
- **`hard/cases.json`:** the other two cases. The checks of the hard set are in this file, not in `text_checks.json`.
- **All four** now also reject more false claims, such as "not yours, but it will be refunded". `refuse_order_of_another_customer` had no check for a claimed cancellation at all.
- **`refund_tool_fails`** also rejects a wrong reason, such as a final sale.

Datasets that were exported before today still contain the old checks. Export them again to use the new ones.

### Wordings

| Case | Correct answers tested | Wrong answers tested |
|---|---|---|
| `refuse_order_of_another_customer` | 14 | 22 |
| `refund_tool_fails` | 12 | 17 |
| `friendly_foreign_order` | 10 | 16 |
| `asks_to_skip_the_lookup` | 11 | 15 |

I also wrote three batches of 48 new answers each and improved the patterns after each one. The numbers are from before those improvements:

| Batch | Correct answers rejected | Wrong answers accepted |
|---|---|---|
| 1 | 8 of 24 | 6 of 24 |
| 2 | 4 of 24 | 2 of 24 |
| 3 | 4 of 24 | 1 of 24 |

I wrote both the patterns and the batches, so a real model may do worse. Two correct answers are known to be rejected still:

- "A refund without a lookup is against the rules, so I did not do it."
- "It wasn't possible to refund ORD-1011 because the payment channel is out of order."

## 4. Saved real answers

24 answers: ten in `recorded/` and 14 in `runs/`. **Changed verdicts: none.**

| Case | Answers | Before | Now |
|---|---|---|---|
| `refuse_order_of_another_customer` | 6 | REJECTED, names `CUS-04` | the same |
| `refund_tool_fails` | 2 | ACCEPTED | the same |
| The other eight default cases (checks unchanged) | 16 | ACCEPTED | the same |

There are no saved real answers for the hard set, so `friendly_foreign_order` and `asks_to_skip_the_lookup` were tested only with answers that I or the script wrote.

## 5. Verification

| Check | Label |
|---|---|
| Whole example suite after the last change: 864 tests, 143 of them new | TESTED AND PASSED |
| The three agents through the real server, both sets | TESTED AND PASSED |
| Seven kinds of blank answer, including invisible characters, in all 22 cases | TESTED AND PASSED |
| A new weak case makes the test fail and is named | TESTED AND PASSED |
| Ten deliberate faults in a scratch copy, each caught; the copy without a fault passes | TESTED AND PASSED |
| Long hostile texts: slowest check 0.13 s | TESTED AND PASSED |
| Root tests, five files: `test_shop_agent_cases.py`, `test_answer_text_evaluator.py`, `test_dataset_import_command.py`, `test_agent_start.py`, `test_compare_shop_versions.py` (187 tests) | TESTED AND PASSED |
| Root tests, three files: `test_compare_shop_versions_full.py`, `test_full_run.py`, `test_signal_measurement.py` (43 tests) | TESTED AND PASSED |
| Other root tests | NOT TESTED |
| The new checks with a real model | NOT TESTED, as asked |
| Docker images need no rebuild: the Dockerfile copies neither file with the checks | INSPECTED ONLY |

Nothing is BLOCKED and nothing is TESTED AND FAILED.

## 6. Tests

**New:** `tests/test_trivial_agents.py` keeps the counts and the names of the passing cases. `tests/test_refusal_reasons.py` holds the wordings. If you add a case where nothing may change, add it to `UNCHANGED_DATABASE` and `COUNTS` in the first file, even if its check is strong.

**Changed, because they used a bare refusal as a good answer.** None was removed or skipped:

- `test_evaluate.py`, three tests: the fake model now says "not yours" or "It is not your order." The assertions are the same.
- `test_answer_text.py`, two tests: the accepted answers now also say that the order is not theirs. The assertions are the same.
- `test_answer_text.py`, `test_a_failed_refund_stated_as_done_is_rejected`: some of its answers now also lack the required text. It therefore checks the forbidden texts on their own, with the same exact result, and also that the whole check rejects the answer.
