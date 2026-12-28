# Shadow test plan (live, observe-only)

**Purpose.** Round 26 simulated a progress heartbeat and found its value rests on two assumed numbers. This test measures them on real work.
- r: of long calls a person labels "stuck", the share that show no progress.
- q: of long calls labeled "working", the share that falsely show no progress.

**Mode.** Shadow: nothing is killed or changed. Tooling is in `tools/shadow/` (hook, watcher, report). Metadata only: tool name, hashed session, timing, CPU use of the call's processes. No commands, paths or outputs are stored.

**Where.** William's own Claude Code sessions via tool-call hooks (decided), after a one-week pilot on one machine to check the signals are usable.

**Labels.** Weekly review list: every long call (over 0.25 of the deadline, default 60 s) plus a 3% random sample of others. Each is labeled stuck or working by a person. Outcome clues (cancelled, immediately retried) may be used to help.

**Two definitions of "no progress" (added before any real data).** (1) CPU idle: the call's processes used under 2% of one CPU over a window of 0.1 of the deadline. (2) Quiet: they read and wrote no bytes at all over that window (from /proc io counters), which also catches a silent busy loop. A drop in a counter (a child process ended) counts as activity. Both are scored; because two are tried, the intervals below use z = 2.24 (about 97.5% each side) instead of 1.96.

**Pre-registered pass rule (before any real data).** Heartbeat supported only if the Wilson interval (z = 2.24) for r lies entirely at or above 0.6 and the interval for q lies entirely at or below 0.1. NOT SUPPORTED if r's interval lies below 0.6 or q's lies above 0.1. Otherwise UNDECIDED and collection continues. The scorer (`shadow_report.py score`) prints this verdict.

**Known limits, stated now.**
1. CPU idleness detects hangs and waits but not loops. The quiet definition adds loops that read and write nothing. A loop that prints or touches files still looks like progress under both, and an honest long silent computation looks like a loop under the quiet definition, so q for that definition may be high. The pilot shows which effect dominates.
2. A waiting-on-network honest call is also CPU idle, so q may be high for exactly the calls that matter. That would be a result, not a failure of the test.
3. Parallel tool calls are excluded because CPU cannot be attributed to one call.
4. The hook's parent process is assumed to be the Claude process. If that is wrong on the Chromebook setup, the pilot will show zero samples.
5. About 100 labeled long honest calls are needed to pin q to roughly 5 points; real runaways may be too rare to measure r from normal work alone. A deliberately looping test tool can measure detection of a hang (r for hangs only) and is not evidence about real runaways.

**Recorder corrected before any real data (2026-12-28).** Checked against Claude Code 2.1.358. (1) A call's duration is now Claude Code's own `duration_ms`; end minus start also counted time spent waiting for the person at a permission prompt. (2) Failed calls are recorded; they have a separate event (`PostToolUseFailure`) the hook did not listen to, so every failure was missing. (3) The recorded process is Claude Code itself; it was the short-lived shell the hook runs in, so the watcher would have found no samples (the risk named in limit 4). (4) `install.py` makes the hook unable to block a tool: a missing script exits with 2, which Claude Code reads as "block". A cancelled call still has no ending. No label or pass rule changed.

**Pilot success criteria.** At least 90% of long calls have 5 or more CPU samples; no hook failure blocks a tool; the weekly review takes under 10 minutes.
