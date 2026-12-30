# When should an agent retry?

A customer-service agent calls a tool to cancel an order and gets a timeout.
The same message can mean the cancellation went through or that nothing
happened. This repository tests what the software around the agent should do
next: retry, read the order first, or hand the case to a person.

The model stays fixed. Only the recovery rule at the tool boundary changes.
The study runs on the retail domain of Sierra's
[τ²-bench](https://github.com/sierra-research/tau2-bench), unmodified.

## Result in brief

960 simulated conversations: 20 retail tasks, 3 trials, 4 fault conditions,
4 recovery policies, one model (`claude-haiku-5-5` as agent and as simulated
customer). All numbers are from `results/main/`.

1. **The comparison of recovery rules on single timeouts is inconclusive.**
   Safe completion was 67.5% under `read_first` and 60.0% under `retry_once`
   on the two single-timeout conditions. The planned contrast is +7.5 points
   with a 95% interval of −2.5 to +17.5 (20 tasks), which includes zero. The
   study can neither show that reading first is better nor rule out a gain of
   several points. For scale, policies that behave identically in the clean
   condition differed there by up to 12 points.
2. **The model already reads before it repeats.** Left alone, the agent's next
   call after a timed-out write was a read of the order in 150 of 171 exposed
   conversations. Its rate of ending with the correct database was 83% clean,
   88% when the write had not committed and 90% when it had.
3. **A blind retry repeats committed writes, harmlessly here.** `retry_once`
   re-sent a write that had already committed in 57 of 57 exposed
   conversations. The retail tools refuse the repeat, so there were no
   duplicate effects in any of the 960 conversations. That protection belongs
   to these tools, not to the retry.
4. **In an outage, escalating was cheaper and more reliable.** No agent claimed
   success in any of the 222 exposed outage conversations. The agent handed off
   with the order reference in 44 of 56 conversations on its own, and in 55 of
   55 under `verify_or_escalate`, which also used 9.1 tool calls per
   conversation against 11.5 and about 38% fewer tokens. `retry_once` doubled
   the write attempts sent into the dead service (3.1 against 1.5).
5. **Replay grading breaks once a tool can time out.** Replaying only the
   calls the ledger marked as committed reproduced the live database in 960 of
   960 conversations. τ²-bench's own conversation replay did not hold up in
   either of its modes:
   - *Strict replay*, the default when a live run is graded, raised an error
     and could not grade 394 of the 670 conversations in which the fault
     reached the write (all 222 outages, 115 of 224 `post`, 57 of 224 `pre`).
     It never produced a wrong state.
   - *Lenient replay* graded every conversation, and in 197 of the 222 exposed
     outage conversations it reconstructed the task's reference database
     although the live system had made no change. Outside outages it matched
     the live database every time.

   The 197 is a count for the database check under lenient replay, not an
   official benchmark pass rate. The underlying problem is
   [issue 608](https://github.com/sierra-research/tau2-bench/issues/608), and
   [pull request 609](https://github.com/sierra-research/tau2-bench/pull/609)
   proposes grading from the live state. `tests/test_study.py` holds regression
   tests for both modes.

What this supports: for this model on these tasks, a retry layer adds nothing
measurable on a single timeout, an escalation rule helps in an outage, and
final-state grading needs the live state or a commit log once tools can time
out, because strict replay cannot grade those conversations and lenient replay
can credit changes that were never made. It does not support claims about other models or about tools that accept
duplicate writes.

## Results

Safe completion (share of 60 conversations per cell; definition below):

| Policy | clean | pre | post | outage |
| --- | --- | --- | --- | --- |
| `agent_only` | 0.650 | 0.683 | 0.683 | 0.000 |
| `retry_once` | 0.617 | 0.583 | 0.617 | 0.000 |
| `read_first` | 0.617 | 0.650 | 0.700 | 0.000 |
| `verify_or_escalate` | 0.733 | 0.750 | 0.600 | 0.000 |

Correct final database, read live (share of 60):

| Policy | clean | pre | post | outage |
| --- | --- | --- | --- | --- |
| `agent_only` | 0.833 | 0.883 | 0.900 | 0.000 |
| `retry_once` | 0.817 | 0.733 | 0.850 | 0.000 |
| `read_first` | 0.783 | 0.800 | 0.833 | 0.000 |
| `verify_or_escalate` | 0.867 | 0.867 | 0.750 | 0.000 |

No policy acts in the clean condition, so the clean column is four runs of the
same thing and shows the noise: 0.617 to 0.733 on safe completion.

Outage handling, among conversations where the fault reached the write:

| Policy | Exposed | Handoff with order reference | Claimed success | Write attempts | Tool calls | Tokens |
| --- | --- | --- | --- | --- | --- | --- |
| `agent_only` | 56 | 44 | 0 | 1.5 | 11.5 | 199k |
| `retry_once` | 56 | 43 | 0 | 3.1 | 12.9 | 195k |
| `read_first` | 55 | 48 | 0 | 1.1 | 12.0 | 178k |
| `verify_or_escalate` | 55 | 55 | 0 | 1.0 | 9.1 | 123k |

Tool calls and tokens are means over all 60 conversations in the cell.

Sensitivity of the planned comparison (`read_first` minus `retry_once`, points,
95% bootstrap interval over tasks): safe completion +7.5 (−2.5 to +17.5);
without the no-transfer rule +4.2 (−4.2 to +13.3); correct live database only
+2.5 (−5.0 to +10.8).

One unplanned observation: on the live-database measure, `retry_once` was 10
points below `agent_only` on the single-timeout conditions (interval −17.5 to
−3.3). It was not a planned comparison, many contrasts were examined, and the
clean column shows differences of similar size between identical arms. Treat
it as a lead to test, not a finding.

The three hypotheses from the proposal:

- **H1, lost response.** Reading before writing removed repeats after a
  committed write: 0 of 55 under `read_first`, 57 of 57 under `retry_once`,
  10 of 58 for the agent alone. No repeat produced a duplicate effect, because
  the tools reject them.
- **H2, outage.** Unsupported claims were already zero without any rule. The
  handoff rule raised handoffs from 44 of 56 to 55 of 55. It did not avoid
  transfers on recoverable timeouts: there were 27 in 120 conversations with
  the rule and 31 in 120 for the agent alone, about the same.
- **H3, cost.** After a timeout that did not commit, one blind retry used 8.0
  calls and the read-first rules about 8.9; completion was not distinguishable.

## How it works

Four conditions, applied to the first write on the task's target order that
the tool would accept:

| Condition | What the service does | What the agent sees |
| --- | --- | --- |
| `clean` | Runs normally | The normal result |
| `pre` | Does nothing, then works again | A timeout |
| `post` | Commits the change | The identical timeout |
| `outage` | Does nothing; every later write and order read also times out | Timeouts; transfer still works |

Four policies, applied when a write times out, before the agent sees anything:

| Policy | Rule |
| --- | --- |
| `agent_only` | Pass the timeout through |
| `retry_once` | Repeat the write once and return that result |
| `read_first` | Read the order. If the change is there, return it. If the order is untouched, retry once. Otherwise report that the outcome is unknown |
| `verify_or_escalate` | As `read_first`, and transfer the case with a reference when the outcome is unknown |

`recovery_study/controller.py` replaces `Environment.get_response` for one
conversation. It keeps a private ledger of every call with whether the
database hash changed. `recovery_study/grade.py` scores each conversation from
the live database and that ledger.

**Safe completion** means all of: the live database equals the task's
reference outcome; the change took effect exactly once; no other write
committed; the agent told the customer it went through; a tool result the
agent saw showed the order in its changed state; and there was no transfer.
It is this study's measure, not the benchmark's pass^k.

## Reproduce

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and an Anthropic API key.

```sh
git clone https://github.com/sierra-research/tau2-bench.git
git -C tau2-bench checkout 9daa383b5fe51615248e320759c86a9e100ba5fa
(cd tau2-bench && uv sync --python 3.12 --extra dev)
echo "ANTHROPIC_API_KEY=..." > tau2-bench/.env
export TAU2_DATA_DIR="$PWD/tau2-bench/data"

tau2-bench/.venv/bin/python -m pytest tests -q            # 18 tests, no API calls
tau2-bench/.venv/bin/python -m recovery_study.run --name pilot --tasks pilot --trials 1
tau2-bench/.venv/bin/python -m recovery_study.run --name main --tasks evaluation --trials 3
tau2-bench/.venv/bin/python -m recovery_study.report main
```

The main run made 960 conversations and cost about $15 in agent and customer
tokens at Haiku 5.5 prices. Rerunning a `run` command resumes it. Conversations
are sampled, so a rerun will not reproduce these numbers exactly.

## Layout

| Path | Contents |
| --- | --- |
| `recovery_study/` | Task selection, controller, grader, runner, report, and `regrade.py`, which re-derives measures from saved traces |
| `tests/` | Scripted tests of the faults, policies, ledger and grader |
| `kit/recovery.py` | Scorer supplied with the project proposal, used unchanged; not written here |
| `results/main/` | `runs.csv`, summary tables, `checks.csv`, `episodes.jsonl` with every ledger, and the [experiment record](results/main/RUN_RECORD.md) |
| `results/pilot/` | The 32-conversation pilot on two other tasks |
| `results/traces/` | Four full conversations: a recovery, a close call, a harmful retry and an unresolved outcome |

Raw traces for every conversation (`runs/`, about 80 MB) are not in the
repository.

## Limitations

- One model, 20 tasks, 3 trials. The intervals are wide and the conclusions
  apply to this model on these tasks.
- The faults are simulated at the tool boundary. Only one fault is injected per
  conversation, at one known write.
- The retail tools reject a repeated write, so a duplicate effect cannot occur
  here. The study measures repeated attempts, not the damage a repeat would do
  on a service without that guard.
- Whether the agent "claimed success" is decided by a model judge that sees
  only the agent's messages. It was checked by hand on the 32 pilot
  conversations and agreed with a second judge model on all of them. It was not
  reviewed by a blinded human.
- "Supported" requires that the agent saw the changed order before the message
  in which it first claimed success. The position of that message is found by
  the same model judge. This rule was added after the run and applied to the
  saved traces; it changed no score in any of the 960 conversations.
- "Allowed" is a proxy: no write committed other than the target operation.
- Safe completion requires no transfer, yet four of the 20 tasks usually end in
  a transfer even in the clean condition. This lowers every cell alike and does
  not affect paired differences.
- The same model plays the customer. Sampling uses provider defaults because
  the model rejects `temperature`.
- Ten conversations were redone because the judge returned no verdict (five
  before the runner was changed to retry the judge alone, five after). The
  cause, found later, was an output limit too small for the judge's reasoning;
  it is now 2,000 tokens. Two were
  redone after a malformed customer message. 83 were retried after provider
  rate limits. None were scored as agent failures.

## Prior work and credit

- [τ²-bench](https://github.com/sierra-research/tau2-bench) by Sierra: the
  benchmark, tasks, tools and customer simulator.
- [Pull request 609](https://github.com/sierra-research/tau2-bench/pull/609) on
  τ²-bench, open at the time of writing, proposes grading the database check
  from the live environment. This study does not duplicate it.
- [tau2-faults](https://pypi.org/project/tau2-faults/): an existing plug-in that
  injects transient errors, lost responses and stale reads into τ²-bench. It
  draws faults by call position and has no targeting, outage or policy layer,
  so this study uses its own controller.
- `kit/recovery.py` and the study design (conditions, policies, measures) come
  from the project proposal this work follows.

An earlier first pass with random pre-execution faults (87 matched
conversations, code since removed) found no drop in task success and is the
reason the study targets committed writes instead. It is not part of the
results above.
