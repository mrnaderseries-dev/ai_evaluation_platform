# Decision log

Owner: Nader Nassreddine. Started on 2026-12-29. The binding short form is in `docs/contracts/next_stage_plan.md`. This file keeps the story: the question, what changed our mind and the reason.

Status: **Built** means the code exists. **Decided** means it does not exist yet. Say only what is built when you write about it in public.

## 1. An error handler instead of one rule per error

- **Question:** the agent did not answer. Is that a failure of the agent?
- **Decision:** one layer says what happened, decides whether a repeat is safe, and keeps evidence for an investigation. A code never says who is guilty.
- **Why:** HTTP 401, HTTP 500 and a dead server were all stored as `AGENT_ERROR`. Two places repeated calls with opposite rules for a timeout.
- **Origin:** the owner asked for the layer and for a way to see when the fault is ours.
- **Status:** connection codes built (H1). One place for repeats and the investigation: decided (H3, H4).

## 2. The agent may say why it stopped, and it is only a claim

- **Question:** an agent says "my model was down". Do we believe it?
- **Decision:** its own field, `claimed_stop_code`. Without support in the events the responsibility is `UNKNOWN`. Support never improves the result.
- **Why:** otherwise a weak agent could excuse every failure.
- **Origin:** the owner asked for separate errors for the agent and chose `UNKNOWN`.
- **Status:** built (H1b).

## 3. A repeat must not hide a weak agent

- **Question:** the first try fails and the second is right. What is the result?
- **Decision:** both facts are kept. Wrong answers, empty answers, step limits and claimed codes are never repeated automatically.
- **Why:** in a test, an agent reported a step limit first and answered second, and the job ended as completed. Nobody saw the first failure.
- **Status:** built for the claimed codes. Decided for the step limit and for invalid output.

## 4. The user sets the step limit

- **Question:** what is the right number of steps?
- **Decision:** there is none for all agents. The user sets it before the experiment, if needed per case. The platform may suggest a number from the baseline.
- **Why:** a stock question needs two steps, a research task thirty. A limit changed after a failure is a way to cheat.
- **Origin:** the owner.
- **Status:** the profile has the field, nothing uses it yet. Decided (H1c).

## 5. Quality and performance are never one score

- **Question:** the new version is smarter but twice as slow. Is it better?
- **Decision:** the user marks each metric before the experiment: `HARD`, `TRADEOFF` or `INFO`. Safety and correctness are `HARD`. Time, steps, tokens and cost are `TRADEOFF`: beyond the declared price the gate asks a human and shows what was gained and lost.
- **Why:** in one score, speed could pay for a data leak.
- **What changed our mind:** time was first planned as `INFO`, because providers are noisy. The owner objected. Noise is a reason to measure better, not to ignore time.
- **Status:** decided. The gate uses it in phase 7.

## 6. Unknown is not zero

- **Question:** an agent does not report its tokens. What do we compare?
- **Decision:** the value is unknown and the case leaves that comparison, with the reason.
- **Why:** the first version of our own measurement gave such an agent 0 calls and 0 tokens. The agent that hides the most would have looked the cheapest.
- **Status:** defect found in review on 2026-12-29, correction requested.

## 7. Invalid output is a symptom

- **Question:** the output is invalid. What do we learn about the agent?
- **Decision:** nothing about the cause. The reason can be the prompt, the input, the environment, the test or a change with a side effect. We record what was invalid and then change one thing at a time.
- **Origin:** the owner.
- **Status:** decided (H2 to H4, phase 8).

## 8. The gate does not wait for the cause

- **Decision:** the gate asks "did it get worse?", root cause analysis asks "why?". A steady failure under equal conditions blocks the release, even when the cause is unknown.
- **Status:** decided.

## 9. A case that both versions fail stays

- **Question:** both versions fail the same case. Is the case wrong?
- **Decision:** the case stays, as an old defect of the agent. A failed safety case blocks the release even if the old version failed it too.
- **What changed our mind:** the first proposal was to remove such cases. The owner objected: the case can be right, and the agent can have had the problem from the way it was built. Removing it would hide that.
- **When a case is questioned:** several really different agents fail it, or its known correct answer does not pass its own checks. Agents with the same model and adapter count as almost one voice.
- **Status:** decided.

## 10. A report shows who says it

- **Question:** the agent says why it stopped. How do we trust that this is the truth and not a shallow answer?
- **Decision:** we do not trust it. The report shows one of three levels: `SAID` (only the agent's word), `SAID_WITH_STEPS` (its reported steps agree, but the source is still the agent) and `OBSERVED` (the platform saw it itself, in the connection or in an experiment of the investigation).
- **Why:** the steps that support a claim are also sent by the agent. An agent that is wrong or lies can fill both, so "supported" must not read as "proven". Even `OBSERVED` says what happened, not why.
- **Limits:** no level improves the result. The investigation says "we suspect", never "the cause is".
- **Origin:** the owner asked how such an answer can be trusted.
- **Date:** 2026-12-30.
- **Status:** decided (H4). Today a claim is only marked `CLAIMED`, with `UNKNOWN` responsibility when no step supports it.

## 11. When a request is sent to the agent again

- **Question:** a request failed. May we send it again, when the agent may have placed an order the first time?
- **Decision:** a repeat needs a reason to believe that it does no harm.
  - It never reached the agent: repeat.
  - It may have reached the agent: repeat only a passing failure (429, 500, 502, 503, a lost connection, a lost worker), and only when the profile shows that repeating is harmless: every tool is `READ`, or its writes go to a stand-in or an isolated copy. If the agent was seen using a tool that the profile does not name, the profile does not count.
  - 504, a timeout while waiting, any other 4xx, invalid output, a step limit and a claimed stop code: never.
- **Limit:** 3 requests per question and version, counted together over HTTP repeats, job repeats and lost workers. The job keeps its own limit of 3, and a lost worker counts.
- **Answered cases:** the first answer is kept and the agent is not asked again. A new job is the way to ask again.
- **What changed our mind:** two proposals were rejected. Never repeating after a possible contact would end a job of 100 cases for one short 503. Three failures for the whole job would do the same to a long job. Repeating a 429 or 503 for an agent without a profile was also considered; the owner asked for the safest choice, and a gateway may send these codes after the agent has worked.
- **Limits:** a profile is a declaration of the user, not a proof.
- **Date:** 2026-12-30.
- **Status:** decided (H3).

## Facts that may be quoted

| Fact | Source |
|---|---|
| A real model leaked the id of another customer while every database check passed. Old version 5 of 5, new version 4 of 5, decision `BLOCKED` | Run of 2026-12-28 |
| One planted missing event turns `ALLOWED` into `INCONCLUSIVE` under rules 5.0.0 | `docs/reports/compare_rules_5.md` |
| A step limit gave an agent a second chance that nobody saw | `docs/reports/error_handler_h1b_design.md` |

These are single experiments on a small synthetic shop. They are not error rates.
