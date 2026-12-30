# Deployment checklist

What someone has to decide or set up before this runs anywhere but a research laptop. Each item names the threat or finding it answers. None of these is a code change; the code already has the hook, and the hook does nothing until the item is done. The order is the order of damage if skipped.

## 1. Put the audit anchor out of the governor's reach (T8)

For the demo HTTP server, start it with `ADJUDICATION_SECURE_MODE=1`: it refuses to start without per-operator tokens, an audit log and an anchor file (`ADJUDICATION_ANCHOR_FILE`). The location of that file is still your decision, as below.

`Governor(anchor_store=FileAnchorStore(path))` publishes the log's head after every write and refuses to start if the log was rewritten, truncated or deleted. It only means something if `path` is somewhere the governor's process can append to but cannot rewrite:

- a file owned by a different user, `chattr +a` set, the governor's user granted append through a group or a setgid directory; or
- an append-only object-store bucket or a second host behind the same two calls (`publish`, `latest`).

The first start with an empty anchor file takes the log as it finds it: nothing is stored yet to compare it with. Do that start on a log you trust, and treat an anchor file that is empty or missing later as an incident. If a start is refused and you have established that the log is right (for example, a disk error left an anchor for an entry that was rolled back), pass a trusted anchor as `audit_anchor=`; it is then used instead of the stored ones.

On the same host under the same user it catches nothing. `tests/test_audit_anchor.py` demonstrates both outcomes. Decide the location, write it down, and check it on a schedule (someone should run `verify()` against the anchor from a third place).

## 2. Choose the transport (T10)

The default is still plain HTTP on loopback. Pick one of these before tokens matter:

- **Kernel and server on one machine: a Unix socket.** `ADJUDICATION_UNIX_SOCKET=/run/gov/gov.sock`, and `UnixSource` in the kernel. No TCP port is opened unless `ADJUDICATION_PORT` is also set. The file is owner-only (600); if the kernel runs as another user, put both in a group and set `ADJUDICATION_UNIX_SOCKET_MODE=660`. Keep it in a directory only the server's user can write to: whoever can create a file at that path can pose as the server.
- **Different machines: TLS with client certificates.** `ADJUDICATION_TLS_CERT`, `ADJUDICATION_TLS_KEY`, `ADJUDICATION_TLS_CLIENT_CA`. The kernel crate has no TLS of its own, so run a forwarder next to it that accepts on a Unix socket and connects with the client certificate. This stunnel configuration was run end to end on 2026-12-28 with the real kernel client and the real server; the same setup with a certificate from another CA was refused and the kernel stayed on its own default:

```ini
[gov]
client = yes
accept = /run/gov/gov.sock
connect = gov.example:8443
cert = /etc/gov/kernel.crt
key = /etc/gov/kernel.key
CAfile = /etc/gov/ca.crt
verifyChain = yes
checkHost = gov.example
```

Issuing, rotating and revoking the certificates is yours. TLS replaces neither the tokens nor item 3.

## 3. Give every operator and every signal source its own credential (T9, T14)

- `Governor(operators=OperatorRegistry)` or `ADJUDICATION_OPERATOR_TOKENS` on the server. Without a registry the governor now refuses every operator action (acknowledging the breaker, approving a loosening, registering a pattern); the demo server opts in with `unverified_operators=True` only when no per-operator tokens are set, and each such action is logged `identity_verified: false`. Before the red team the default accepted any name, and the breaker could be reset by any API caller (T18).
- `Governor(signal_sources=OperatorRegistry)`: without it a monitor's source name is a claim. One credential per source lets a buggy source be attributed and revoked.
- These are shared secrets, not signatures. A person who can read the process memory can forge any operator. Asymmetric signatures are not built.

## 4. Register expected-load patterns through an operator, not the classifier (T4)

On by default (`Governor(strict_patterns=True)`). Do not turn it off: without it anyone who can call the classifier registers a pattern that excuses their own traffic.

## 5. Choose the trap policy thresholds for the workload, per class

The 1% rate threshold is a workload parameter: the traces hold labelled agents at 0.6%, 0.8%, 1.5% and 2% on both sides of it, and no trap-count rule separates them. `TrapPolicy(min_rate_by_class=...)` with `TrapBridge(agent_class=...)` lets an operator set an allowance per agent class above that class's natural timeout tail. Write down each class's tail and the threshold chosen above it. Agents slow from their first task will be tightened regardless (accepted limit; a person restores them).

The drift factor of 1.5 is flat down to 1.3 and breaks at 2.0 for 2x regressions. Leave it.

## 6. Choose the canary share

`TrapPolicy(validate_after=4, canary_share=...)`. The canary is the validation layer's only evidence. At 10% it confirms gross harm in about 7 slices and marginal harm in 20 or more; confirming benefit is almost impossible. A larger share resolves verdicts faster and gives up that share of the saving on hung tasks (round 6 of `docs/TRACE_TEST_PLAN.md` prices 10, 20 and 30%). Decide what a wrong tightening costs you against what a hung task costs you, and set the share from that. **Set `canary_key`** to a secret the agents cannot read; without it the canary is every tenth task by sequence number, and an agent that completes exactly those and hangs the rest turns the validation layer into a loosening lever (T16). The kernel must not reveal to a task which deadline it runs under.

## 7. Decide the breaker cap and who acknowledges it

`max_auto_tightenings=3` means automation can take at most about 27% off a limit before a named person must acknowledge. That is also the most it can save on a runaway. A boundary with less than 27% headroom will be hurt by a wrong tightening. Raise the cap only for limits with headroom; name the person who acknowledges holds and how they are paged.

Or let nothing tighten on its own at first: `ADJUDICATION_ADVISORY=1` turns every automatic tightening into a recommendation a named operator approves or rejects, and the answers are the first labelled data on whether the thresholds suit your workload (`docs/ADVISORY_MODE.md`). It only works if someone answers within about a day and reads before approving: on the traces, approving everything cost honest agents 3 to 4 times what automatic mode does.

## 8. Name the person who handles restore requests, and how often

Limits only go down on their own. The validation layer files a restore request when a tightening is confirmed harmful, and the drift rule files one when a regression is held after a limit was already cut. Everything else accumulates until someone reviews it. Decide the review cadence (the proposal's own number was quarterly) and the route (`GET /pending`, `POST /decide` on the adjudication server). About half the restore requests on inflating attackers are ones the person should refuse.

## 9. Enforce token and memory caps in the kernel, or do not govern them

The kernel example enforces the deadline only. The trace replays found that tightening token and memory caps added collateral and no benefit (a leak exceeds any cap), so the recommended policy governs the deadline only (`reasons=("deadline_exceeded",)`). Do not switch the other two on without a reason and a measurement.

## 10. Implement the canary in the kernel

The Python model runs the canary; the Rust kernel example does not. A kernel that implements the loop must run the share `TrapBridge.canary_plan()` asks for on the original deadline and report both groups' counts through `observe_transactions(..., canary_tasks=, canary_deadline_traps=)`. Until then the validation layer has no evidence in production.

## 11. Keep the claims to what was measured

The system is self-hardening in the safety direction and not self-judging. It has not run on real traffic. Statistical detection on real telemetry cries wolf and is not fit to act on unattended. Say "bounded autonomy with human-gated loosening and validated tightening", and point at `docs/STATUS.md` for the numbers.

## 12. Match the kernel's quantile definition to the bridge's (red team K1, K4)

- The drift and excess rules sit on the completed-duration median and nearest-rank quantiles. The Python model used numpy's definitions and disagreed with the Rust example on most slices by under 1%, which flipped releases and verdicts. The model now uses the kernel's (`sorted[len/2]`, round half away from zero). A production kernel that reports any other definition must be modelled with that definition before its results are trusted.

## 13. Set the deadline with the headroom the results assume, or expect the honest-agent numbers to be different (red team T1)

- Every honest-agent result in rounds 4 to 11 was measured with the deadline 4 to 17 times above the honest medians. At three times the slowest honest median the tail agents are tightened in most seeds and the pooled honest cost is several times higher; the cap bounds the damage per agent, the thresholds do not prevent it. Round 12b measures this. If the production deadline is tight, use per-class thresholds (item 5) and a smaller cap (item 7), and price the kills in time (`net_burn_ns` in the harness), not in points.
