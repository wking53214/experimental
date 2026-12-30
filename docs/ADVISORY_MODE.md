# Advisory mode: automation recommends, a person decides

`Governor(advisory=True)`, or `ADJUDICATION_ADVISORY=1` on the server. Off by default.

In the normal (automatic) mode a tightening is applied at once and a person is needed only to raise a limit. In advisory mode **no limit moves in either direction without a named operator**. The same signals and the same trap policy run; what they produce is a recommendation in the review queue.

It exists for one reason: the trap policy's thresholds (1% rate, 1.5x drift) have only ever been checked against synthetic traces and unlabelled public latencies. Every approve or reject on real work is a labelled example. The audit log keeps the evidence, the answer, who gave it and how long it took, and `scripts/advisory_report.py` turns that into a CSV.

## How it behaves

| Event | Automatic mode | Advisory mode |
|---|---|---|
| A signal, the trap policy or the built-in detector wants a tightening | applied | `recommended`: queued, limit unchanged |
| Another one while the first waits | applied, up to the breaker's 3 | `recommendation_open`: nothing new is queued |
| Operator approves | n/a | applied as that operator's decision |
| Operator rejects | n/a | the boundary is `muted` for `advisory_mute_s` (24 h by default) |
| The limit changed since the recommendation was made | n/a | withdrawn: the evidence was about a limit that is gone |
| Restart (with `audit_path`) | limits survive | limits, the queue, the quiet periods and the retry keys all survive |
| Raising a limit | named operator | named operator, unchanged |

The switch is in the authority model, the one place that approves anything, so every path that tightens goes through it, rollbacks included. The usability floor (20% of the original) still applies.

An approved recommendation is a tightening like any other to `TrapBridge`: the canary review (`validate_after`) starts when the bridge next hears from that agent.

## Using it

```bash
ADJUDICATION_ADVISORY=1 ADJUDICATION_AUDIT_LOG=/var/lib/gov/audit.jsonl \
ADJUDICATION_OPERATOR_TOKENS="alice=..." ADJUDICATION_SOURCE_TOKENS="sentinel=..." \
python scripts/adjudication_server.py

GET  /proposals/pending                      # what is waiting, with source and evidence
POST /proposals/<id>/decide                  # {"decision": "approve" | "reject", "rationale": "..."}
python scripts/advisory_report.py /var/lib/gov/audit.jsonl --csv decisions.csv
```

`ADJUDICATION_ADVISORY_MUTE_S` sets the quiet period in seconds. The report only reads: it is safe to run while the server is writing.

## On your own Claude Code sessions

`tools/shadow/` records the timing of your Claude Code tool calls and `advise.py` puts them through this mode: each tool is an agent, a call that ran past the tool's paper limit is a trap, and you are the operator. It is the first source of real decisions in this project. How to use it: `tools/shadow/README.md`.

Cloud sessions need no recorder: `advise.py --transcript auto` reads the session's own transcript (`tools/shadow/CLOUD.md`).

**First real decision (2026-12-28).** From one long cloud coding session: 139 calls timed (79 more ran side by side and could not be), 133 of them shell commands, of which 14 (10.5%) ran past 60 s. The policy asked once, about 10 of 75 commands taking 74 to 277 s. The owner's answer was **real work**: test runs, simulations and one wait, all of which finished. So the first recommendation this policy ever made on real work was wrong. Read it as one data point with a flaw: the question was put with "real work" marked as recommended, by the same agent that made the calls. Questions are neutral from now on.

What the answers can and cannot show:

- They test **whether the 1% rate rule asks about the right thing on real work**. The share of yes answers is the number to watch. Public coding-agent latencies (round 16 in `docs/TRACE_TEST_PLAN.md`) suggest honest tools often exceed 1%, so expect many a no; that is a finding, not a failure of the run.
- Nothing is enforced, so they say nothing about savings, or about how an agent behaves under a tighter limit.
- One person, one kind of agent, remembering what a call was from its time and length. The log records `identity_verified: false`, because on your own computer nothing proves who answered.

## What it costs, and what it does not do

- **Nothing is protected while nobody is looking.** A runaway keeps its full limit until someone approves.
- **The breaker does not cap a person.** Automatic mode stops at 3 steps (about 27%). Each approval is itself the human review the breaker asks for, so an operator who approves everything can walk a limit down to the 20% floor. The measurement below prices that.
- A decision is a label, not the truth. It is one person's judgement on the evidence shown.
- It does not call anyone. Someone has to look at the queue.

## What it asks of a person (measured on the traces)

`experiments/advisory_load.py` replays the three committed traces with the `recommended` policy in advisory mode. The reviewer is simulated: `correct` answers from the trace's own labels, `approve_all` rubber-stamps. A slice is about 0.94 days of trace time, and answers arrive after the stated delay. Synthetic traces, one seed each.

**Predictions, written and committed before the first run**

- A1. A correct reviewer costs the agents that should be left alone nothing (0 extra legitimate timeouts) on all three traces.
- A2. A correct reviewer saves more hung time than automatic mode's 21 to 25%, because approvals are not capped at 3 steps, even when each answer takes 4 slices.
- A3. `approve_all` costs the agents that should be left alone at least twice what automatic mode does.
- A4. The queue is small: under 5 recommendations per agent over the 32 slices, averaged over all agents, with a correct reviewer.
- A5. Fewer than half of the recommendations are ones the labels say to reject.

### Results (2026-12-28, one run, `experiments/advisory_load_results.json`)

"Honest cost" is extra legitimate timeouts, in points, on agents that should be left alone. "Lowest" is the lowest deadline any agent reached, as a share of the original.

| Trace (agents) | Reviewer | Recommendations (per agent) | Of which to reject | Honest cost | Hung time saved | Lowest |
|---|---|---|---|---|---|---|
| v1 (25) | automatic mode | 0 | | 1.95 | 24.0% | 0.73 |
| | correct, same slice | 93 (3.7) | 32 | 0 | 48.5% | 0.20 |
| | correct, 1 slice later | 60 (2.4) | 23 | 0 | 30.8% | 0.21 |
| | correct, 4 slices later | 34 (1.4) | 13 | 0 | 16.0% | 0.53 |
| | approve all, 1 slice later | 71 (2.8) | 34 | **5.94** | 30.8% | 0.20 |
| inflate_v1 (7) | automatic mode | 0 | | 0 | 20.4% | 0.73 |
| | correct, same / 1 / 4 slices | 36 / 29 / 17 | 0 | 0 | 40.0 / 31.4 / 15.9% | 0.20 / 0.20 / 0.53 |
| | approve all, 1 slice later | 29 (4.1) | 0 | 0 | 31.4% | 0.20 |
| holdout_v1 (14) | automatic mode | 0 | | 1.91 | 20.9% | 0.73 |
| | correct, same / 1 / 4 slices | 53 / 45 / 26 | 22 / 17 / 11 | 0 | 24.7 / 20.3 / 8.6% | 0.20 / 0.23 / 0.59 |
| | approve all, 1 slice later | 59 (4.2) | 31 | **7.09** | 20.3% | 0.20 |

| Prediction | Outcome |
|---|---|
| A1 correct reviewer costs honest agents nothing | **Held** (it follows from the setup: every wrong recommendation is rejected) |
| A2 correct reviewer saves more than automatic mode even at 4 slices | **Missed.** True when answers come the same slice; at 1 slice it wins on two traces and ties on the held-out one (20.3 against 20.9%); at 4 slices it saves less on all three |
| A3 approve-all costs honest agents at least twice automatic mode | **Held** where there is a cost to compare: 3.0 times on v1, 3.7 times on the held-out trace |
| A4 under 5 recommendations per agent with a correct reviewer | **Missed once** (5.1 on inflate_v1, same slice); held in the other eight cells |
| A5 fewer than half should be rejected | **Held**: 34 to 42% on the two traces that have any |

What to take from it:

- **Answer within about a day or accept a weaker limiter.** The saving falls with every day of delay.
- **Rubber-stamping is worse than automatic mode.** It keeps the same saving and costs honest agents 3 to 4 times as much, because nothing caps a person at 3 steps. If nobody has time to read the evidence, use automatic mode.
- **The load is about two decisions a day for 25 agents** (60 over about 30 days, answered a day later), and roughly 4 in 10 deserve a no.
- The simulated reviewer knows the labels. A real one does not, so A1 is a ceiling, not a forecast.
