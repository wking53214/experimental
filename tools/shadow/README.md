# Shadow tooling for your own Claude Code sessions (metadata only, never blocks)

Two uses of one recorder: answering yes or no to recommendations (below), and the progress-heartbeat test (further down).

## Say yes or no to real recommendations

```bash
python3 tools/shadow/install.py          # once per computer; keeps your other settings and hooks
# ... work as usual for a few days ...
python3 tools/shadow/advise.py           # asks about each tool whose calls ran long; needs numpy
```

The question is always the same: were most of these long calls stuck? Yes agrees with the suggestion, no keeps the limit and stays quiet about that tool for a day. **The limits exist on paper only: nothing is ever stopped or slowed.** `advise.py raise Bash 300` raises a tool's limit yourself. `install.py --remove` takes the recorder out. Your answers as data: `python3 scripts/advisory_report.py ~/.stack_shadow/decisions.jsonl --csv decisions.csv`.

What is recorded: tool name, start and end time, Claude Code's own duration, whether the call failed, a hashed session id and a process id. Never commands, paths, outputs or error text. It stays in `~/.stack_shadow` on that computer.

Good to know:

- Only the computer where it is installed is recorded. A cloud session is a fresh machine each time, so use its own transcript instead: [CLOUD.md](CLOUD.md).
- A tool is judged in groups of 25 calls, so rarely used tools take a while.
- A call you cancelled, or refused at the permission prompt, never reports an ending. Those are counted but not judged, although a cancelled call may well have been the stuck one.
- Limits start at 60 s (15 minutes for subagents). Questions, plan approval and other tools that wait for you are left out.

## Test the progress heartbeat

1. Install the recorder as above. It writes to `~/.stack_shadow/calls.jsonl` (set `STACK_SHADOW_LOG` to change it; `STACK_SHADOW_SAMPLES` sets the watcher's sample file, default `~/.stack_shadow/samples.jsonl`).
2. Run `python3 shadow_watcher.py` in the background. It samples CPU use of the running call's processes each second.
3. Weekly: `python3 shadow_report.py review --deadline 60`, fill the `label` column with `stuck` or `working`, then `python3 shadow_report.py score --labels review.csv`.

The report scores two definitions of no progress: CPU idle, and no bytes read or written. Limits (see docs/SHADOW_TEST_PLAN.md): CPU idleness detects hangs and waits, the I/O check adds silent loops (and may flag honest silent computation); concurrent tool calls are excluded; nothing is stored about commands, paths or outputs.
