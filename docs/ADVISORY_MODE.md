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
