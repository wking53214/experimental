# Deadline events from a real kernel

What a kernel's supervisor really did to governed runs, sent back to this service (P3-2 deadline contract v1, sections 3 to 5).
The code is `integrations/deadline_events.py`; the sender is `stack-deadline-report` in STACK-Kernel. Off unless configured.

## Turning it on

| Setting | Meaning |
|---|---|
| `ADJUDICATION_DEADLINE_STATE` | The file the intake saves to. Setting it turns the intake on. |
| `ADJUDICATION_AUDIT_LOG` | Required with it: the other half of what is saved is there. |
| `ADJUDICATION_ADVISORY=1` | Required with it: events may lead to a recommendation, never to a tightening on their own. |
| `ADJUDICATION_DEADLINE_MAX_AGE_S` | How old the last report may be before everything from that kernel reads "unknown". Default 60. |
| `ADJUDICATION_SOURCE_TOKENS` | Give the reporter its own source token. Where source tokens exist, nobody else may send events. |

`GET /deadline-events?kernel_id=ID` gives the last saved position, `POST /deadline-events` takes one batch, `GET /deadline-status`
shows every agent. 200 to a batch means it is on disk. 409 names the position it must start from. 503 means the state could not be
saved; the service then takes nothing more until it is restarted.

## What it promises, and how

- **Counted once.** Only the last position per kernel is remembered. A batch at or before it is a repeat and changes nothing.
- **Not lost.** The batch is saved, with everything TrapBridge learned from it, before it is confirmed. The file is replaced whole.
- **Not missing quietly.** A batch that does not start at the saved position is refused. Silence, a gap, an overdue run, or a last run
  whose end nobody knows all read "unknown", with the reason. So does everything after a restart, until the next report.
- **Not mistaken.** Only `supervisor` events reach TrapBridge, and only confirmed kills count as traps. `simulated` events are kept
  apart. An unmarked event, an unknown version, an extra field, or a token or memory event is refused and counted.
- **Bounded.** At most 256 agents and 16 kernels. Agents past that are counted as untracked and read "unknown".

## What it does not show

- That the sender is honest: it is whoever holds the token. The sender checks the kernel's signatures; this side does not see them.
- That an agent's name is true.
- How long a killed run would have taken.
- `healthy` means "reported, recently and completely". It says nothing about whether the agent does good work.

A state file and its audit log belong together. If one is lost or restored alone, the service refuses to start on the other. Without the
state file it starts from the beginning of the kernel's record and counts everything again; the audit log keeps that from repeating a
recommendation.
