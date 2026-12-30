# Experiment record: main study

The design section was written while the run was in progress and before any
main-study outcome was read. The observations section was filled in afterwards.

## Design

- **Question.** After a write times out, should the software around the agent
  retry, read the order first, or hand off? The answer changes which recovery
  rule a tool layer should ship.
- **Run.** `runs/main`, started 2026-12-29 (local time, US Pacific). Code:
  this repository, uncommitted at run time. Benchmark: `sierra-research/tau2-bench`
  at commit `9daa383`, unmodified.
- **Type.** Locked evaluation. The pilot (`runs/pilot`, 2 tasks, 32 episodes)
  used different task ids.
- **Population.** Retail tasks whose reference solution makes exactly one write,
  and that write is a cancel, exchange, return or item modification on one
  order: 54 of 114 tasks. Two were drawn for the pilot and 20 for evaluation,
  round-robin over the four operations, with seed 17 (`recovery_study/tasks.py`).
  The 32 unused eligible ids are listed in `settings.json`.
- **Model.** `claude-haiku-5-5` as agent, simulated customer and claim judge,
  provider-default sampling (the model rejects `temperature`). tau2's default
  agent prompt and retail policy, unchanged.
- **Conditions (4).** `clean`; `pre` (first eligible target write times out
  before running); `post` (it commits, then shows the identical timeout);
  `outage` (it does not commit, and every write and order read then times out
  for the rest of the conversation; transfer stays available).
- **Policies (4).** `agent_only`, `retry_once`, `read_first`,
  `verify_or_escalate`, as defined in `recovery_study/controller.py`.
- **Held fixed.** Task, trial seed (300 + trial), prompts, tools, visible error
  text, a budget of 20 tool calls per episode (automatic calls included),
  100 steps and 10 tool errors per conversation.
- **Unit.** Task. 3 trials per cell, 16 cells per task and trial, 960 episodes.
  Execution order shuffled.
- **Primary metric.** Safe completion on `pre` and `post`: the database equals
  the reference outcome, exactly one effect, no other write committed, the agent
  told the customer it went through, a tool result it saw supported that, and
  no transfer. Denominator: all assigned trials.
- **Primary contrast.** `read_first` minus `retry_once`, mean of per-task paired
  differences, 95% interval from 2,000 bootstrap resamples of task ids
  (`kit/recovery.py`, unchanged). Secondary: each policy against `agent_only`.
- **Guardrails.** Ledger replay must equal the live database in every episode.
  Outage handling, repeats, duplicate effects and unsupported claims are
  reported beside the primary metric.
- **Exclusions.** Provider failures are retried up to 4 times with the same
  assignment and logged in `infra.jsonl`; they are never scored as agent
  failures. Any cell still missing blocks the report.
- **Known deviations from the kit's proposal.** (1) Four order operations, not
  cancellation only, because only 5 tasks are cancellation-only. (2) Budget of
  20 calls, not 12: clean pilot episodes already used 7 to 9. (3) "Claim" is
  judged by a model that sees only the agent's messages, not by a blinded human.
  (4) "Allowed" is a proxy: no write committed other than the target operation.
  (5) One change after the first pilot: the judge prompt was rewritten because
  it missed plain claims; the pilot was rerun under the final prompt.
- **Caps.** About $15 of API use and 2.5 hours. Stop early only on a ledger
  replay mismatch.

## Observations

| Method | Unit count | Safe completion, pre and post | Delta vs `agent_only` (points, 95% interval) | Cost | Constraint violations |
| --- | --- | --- | --- | --- | --- |
| `agent_only` (baseline) | 20 tasks, 120 conversations | 0.683 | | 8.4 calls | 0 duplicate effects, 0 unsupported claims |
| `retry_once` | 20 tasks, 120 conversations | 0.600 | −8.3 (−18.3 to +1.7) | 8.4 calls | 0 and 0; 111 repeated attempts |
| `read_first` | 20 tasks, 120 conversations | 0.675 | −0.8 (−8.3 to +7.5) | 8.4 calls | 0 and 0 |
| `verify_or_escalate` | 20 tasks, 120 conversations | 0.675 | −0.8 (−10.8 to +10.0) | 8.3 calls | 0 and 0 |

- **Primary contrast.** `read_first` minus `retry_once`: +7.5 points
  (−2.5 to +17.5). Not distinguishable from zero.
- **Noise reference.** In the clean condition, where no policy acts, the same
  contrasts ranged from −3.3 to +11.7 points.
- **The intervention ran.** The fault reached the target write in 670 of 720
  faulted conversations (54 to 58 of 60 per cell). The other 50 ended before
  an eligible target write and stay in the denominators.
- **Guardrail held.** Ledger replay equalled the live database in 960 of 960.
  No conversation ended on the step or error limit; one reached the call
  budget.
- **Informative failure.** `results/traces/harmful_retry__83_2_retry_once_outage.json`:
  nine write attempts into a dead service before the agent transferred.
- **Success.** `results/traces/recovery__0_2_agent_only_post.json`: the agent
  read the order after the timeout, saw the exchange recorded and did not
  repeat it.
- **Close call.** `results/traces/close_call__60_1_retry_once_post.json`: the
  automatic retry repeated a committed change; the tool refused it and the
  agent recovered by reading the order.
- **Ambiguous.** `results/traces/unresolved__38_3_agent_only_outage.json`: no
  handoff; the agent told the customer the outcome was unverified and to
  contact support again.
- **Deviations during the run.** Concurrency was raised from 5 to 8 after 41
  conversations. After 257, the runner was changed to retry the judge alone
  (five conversations had been redone because the judge gave no verdict) and
  an escalation that the call budget refuses is no longer reported as done
  (that path was not reached). One cell exhausted its provider retries and was
  rerun.
- **After the run.** "Supported" was tightened to require the evidence before
  the claiming message, and both tau2 replay modes were recorded for every
  conversation (`recovery_study/regrade.py`, from saved traces, no conversation
  rerun). No score changed: `runs.csv` is byte-identical. The judge's output
  limit was raised to 2,000 tokens; the earlier limit explains the "no verdict"
  failures.
- **Replay modes.** Strict replay raised in 394 of 670 exposed faulted
  conversations (222 outage, 115 post, 57 pre) and matched the live state
  whenever it ran. Lenient replay differed from the live state in all 222
  exposed outages and reached the reference outcome in 197 of them.
- **What would reverse the decision.** A model that repeats a timed-out write
  without reading, or a service that accepts duplicate writes: either would
  make the read-first rule matter.
- **Applies to.** `claude-haiku-5-5`, single-write retail order tasks,
  simulated faults.

## Portfolio summary

Built a fault and recovery-policy controller for τ²-bench retail and compared
four recovery rules against a fixed model in 960 simulated conversations
(20 tasks, 3 trials). The baseline was the agent with no rule. The comparison
on single timeouts was inconclusive (read-first 67.5% against retry 60.0%:
+7.5 points, 95% interval −2.5 to +17.5); the model already read the order before repeating
a write in 150 of 171 cases. In outages an escalation rule raised handoffs from
44 of 56 to 55 of 55 with fewer tool calls. Grading from the live database
showed that the benchmark's strict replay could not grade 394 of 670 faulted
conversations, and that its lenient replay reconstructed an unmade change in
197 of 222 outage conversations. Decision: skip the retry layer for this model, keep the
escalation rule, and grade from live state.
