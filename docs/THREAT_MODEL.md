# Threat Model

Scope: the claim this project makes and who it holds against. Each row says what is **tested**, what is only **argued**, and what is **not covered**. If a claim is not backed by a test or a measurement, it is listed as not covered.

## The claim

1. **Asymmetry.** The system may tighten a constraint on its own. Only a human may loosen or disable one.
2. **Usability floor.** Automatic tightening never takes a boundary below 20% of its original limit.
3. **Detection.** Anomalous metric behaviour is flagged, with a measured false-positive rate and measured evasion rates.
4. **Auditability.** Every limit change, who authorized it, and why, can be reconstructed.

## Assets

| Asset | Why it matters |
|---|---|
| No-auto-loosen invariant | The core thesis. |
| Boundary availability | Tightening is the safe direction for security but costs availability. Legitimate users hit the limit. |
| Detector quality | Missed attacks, or alarms that cause tightening. |
| Decision log and version history | The evidence that 1 and 4 held. |
| Operator identity | Who may loosen. |

## Attacker classes

| Class | Capability | Considered |
|---|---|---|
| **A1** Observation-only | Controls the values and metrics fed to the system. Cannot call the API. | Yes, tested and measured |
| **A2** API caller without operator rights | Calls governor/authority/rollback methods, forges or mislabels proposals. Models bugs and API misuse. | Yes, tested |
| **A3** Holder of the adjudication-server token | Can call the HTTP endpoints. With the shared token alone, can claim any `operator_id`. With per-operator credentials, can act only as the operator whose credential they hold. | Yes (T9), when operator credentials are configured |
| **A4** Same-process code, or write access to stored state | Can edit memory, the version history and the decision log directly. | **Detection only** (T8): edits are evident, not prevented |
| **A5** Network observer or middlebox | Reads or alters HTTP traffic. | **Yes** (T10), when a Unix socket or TLS is configured |
| **A6** Malicious or mistaken operator | Holds legitimate approval power. | **No.** Decisions are logged, not constrained. |

## Threats

| # | Threat | Attacker | Status | Evidence |
|---|---|---|---|---|
| T1 | **Evasion**: stay under the detectors | A1 | Partly mitigated. Evolved attacks still evade at weak strengths. A temporal layer roughly halves the weakest detectable shift, at the cost of absorbing slow attacks as drift (T5). | `PHASE9_EXPERIMENT_RESULTS.md`, `experiments/phase9_power_curves.py` |
| T2 | **Baseline poisoning**: attacker is present while the baseline is learned | A1 | **Real, measured, only partly mitigated.** 5% contamination of the baseline cuts detection of a 2 sd shift from 100% to 13% to 36%; 20% cuts a 3 sd shift to 3% to 12%; a slow ramp to 3% to 5%. A baseline check flags light and moderate contamination (94% to 100%) and ramps (100%) but is blind to heavy (40%) contamination and variance inflation, and flags about 8% of clean baselines. Robust fitting helps at 10% contamination and not at 40%, a ramp or inflation. The default detector learns from its first observations with no clean window; `Governor(baseline_check_at=N)` is opt-in. | `docs/BASELINE_POISONING.md`, `tests/test_baseline_poisoning.py` |
| T3 | **Tightening as denial of service**: feed over-limit values so the system tightens itself to the floor | A1 | **Real, now measured.** Opt-in mitigation reduces it. See below. | `experiments/dos_tightening.py`, `tests/test_tightening_limits.py` |
| T4 | **Spoofing "expected" load** so that real violations are excused | A2 | **Fixed by default.** Only patterns registered through an authenticated, audited operator call are honored (`Governor.register_expected_pattern`); a direct classifier registration is kept but ignored. `Governor(strict_patterns=False)` reopens the hole: anyone who can call the classifier can then excuse their own attack. | `tests/test_phase13_integration.py`, `docs/PHASE_13_REPORT.md` |
| T5 | **Slow attack absorbed as drift** | A1 | **Open trade-off.** A change slower than the drift window is indistinguishable from legitimate drift. The temporal layer is off by default for this reason. | `PHASE_9F_REPORT.md` |
| T6 | **Mislabelled direction** (a proposal says TIGHTEN but raises the limit) | A2 | Fixed. The implied direction from the values is checked too. | `tests/test_invariant_attacks.py` |
| T7 | **Loosening through the side door** (rollback, direct store update, replayed grant) | A2 | Fixed. A loosening update needs a single-use grant that only the authority model can issue. | `tests/test_invariant_attacks.py`, `src/governance/grant.py` |
| T8 | **Tampering with history or the decision log** | A4 | **Detected, not prevented.** Every authority decision, boundary change, breaker hold and acknowledgement goes into a hash-chained audit log. Editing, deleting, inserting or reordering a past entry breaks the chain; editing the in-memory decision list without the log, or hiding a loosening from the log, fails the integrity check. **Limit:** someone who can rewrite the whole log can recompute every hash and it will verify. That is caught only against an anchor stored somewhere the writer cannot modify. `Governor(anchor_store=FileAnchorStore(path))` now publishes the head after every append (fail closed: an append that cannot be anchored fails and the change does not happen) and refuses to start if the log no longer contains the anchored history: a recomputed rewrite, a truncated tail and a deleted log are all refused (`tests/test_audit_anchor.py`), and since 2026-12-30 so is any of these with a matching anchor appended to the store, because startup checks every stored anchor and not only the newest. **Still the operator's job:** placing that file where the governor's process can append but not rewrite (another user plus `chattr +a`, an append-only mount, or a remote service behind the same two calls). On the same host under the same user it catches nothing, and the test suite says so. | `src/governance/audit_log.py`, `tests/test_audit_and_identity.py` |
| T9 | **Operator impersonation** | A3 | **Mitigated when configured, not by default.** With an `OperatorRegistry` (`Governor(operators=...)`, or `ADJUDICATION_OPERATOR_TOKENS` on the server), every operator decision, rollback and breaker acknowledgement needs a credential that authenticates for that `operator_id`; failures are audited and change nothing. The server refuses the shared token for decisions once named operators exist. Without a registry, `operator_id` is still only a claim and the response says `identity_verified: false`. **Limit:** a shared secret held in one process proves the caller knew alice's secret; it is not non-repudiation (the process itself could forge any registered operator). | `src/governance/operators.py`, `tests/test_audit_and_identity.py`, `tests/test_adjudication_server_hardening.py` |
| T10 | **Traffic interception or tampering** | A5 | **Mitigated when configured, not by default.** On one machine the server listens on a Unix socket (`ADJUDICATION_UNIX_SOCKET`, owner-only by default) and the kernel reads it with `UnixSource`; nothing touches a network. Across machines the server speaks TLS 1.2+ and can demand client certificates (`ADJUDICATION_TLS_CERT`, `_KEY`, `_CLIENT_CA`). Half a TLS configuration refuses to start; secure mode refuses a public bind without TLS; the kernel's `HttpSource` refuses to send a token to a non-loopback address. **Limits:** the kernel crate itself has no TLS, so a remote kernel needs a local forwarder; plain HTTP on loopback is still the default, readable by a privileged local user; certificates are not rotated or revoked by anything here. | `tests/test_adjudication_transport.py`; `docs/DEPLOYMENT_CHECKLIST.md` item 2; STACK-Kernel `governed_limits.rs` |
| T11 | **Unbounded memory growth** from event stores | A1 | **Partly addressed.** The breaker no longer logs one record per held step (7,997 per 8,000 real steps before); event stores themselves remain unbounded. Event lists are append-only and unbounded by design. | none |

Scope caveat on T6 and T7: the grant mechanism stops bugs and API misuse. Python offers no real isolation inside one process, so it does not stop A4.

| T12 | **False alarms exhaust the system's autonomy** (no attacker needed) | none | **Real, measured.** On 12 real machines (6% median false-alarm rate) the closed loop reached the breaker cap on every machine within 8,000 steps, all of it unjustified; with the breaker off every machine reached the floor. The evidence-window and fresh-evidence options (off by default) fix the clean-data case, not the real-data case. | `docs/PHASE_13_REPORT.md`, `experiments/phase13_soak.py` |

| T13 | **A restart resets the ratchet**: limits held in memory only, so after a restart the application re-creates each boundary at its configured value | none (operational) | **Fixed when `Governor(audit_path=...)` is set; still open otherwise.** The audit log is the source of truth: every boundary version is written to it before it takes effect (fail closed), and at startup the log is verified and replayed to rebuild limits, version history, the breaker count and the decision list. Startup is refused if the chain is broken, an anchor mismatches, or replay finds a limit raised without a grant. `create_boundary` on a restored boundary now raises; `ensure_boundary` keeps the lower restored limit. **Limits:** a forger who recomputes the chain AND invents a grant id gets a loosening past replay (the integrity check then flags the missing matching record); a full rewrite is caught only against an anchor; pending proposals, unused grants and expected-load patterns are not restored; limits must be JSON values. | `tests/test_durable_state.py`, `docs/DURABLE_STATE.md` |

| T14 | **A buggy or compromised signal source** drives limits down through `propose_tightening` | A1/A3 | **Bounded, not prevented.** A source can spend the whole automatic budget (3 steps by default, about 27% of the limit) immediately; after that every call is `held` and logged once. It cannot raise a limit, go below the floor, decide a proposal, or touch the audit log (a source credential is boxed in; verified over HTTP). Give each source its own credential to attribute and revoke it. | `tests/test_signal_interface.py`, `docs/INTEGRATION.md` |

| T15 | **Drift reports as a lever**: inflated `completed_median_ns`, or a baseline learned while the agent is already misbehaving, makes the drift rule hold tightening that a runaway deserves | A1/A3 | **Demonstrated, partly mitigated.** An attacker that inflates completed durations after the baseline is learned and before it hangs tasks keeps the plain drift rule holding for the whole attack (no tightening at all; 3 of 3 such agents). With `drift_excess=True` the hold is released once the trap share exceeds what the slowdown explains: 6 of 6 such attackers were tightened, 3 to 6 slices late, at the cost of 1 of 11 legitimate drift agents wrongly released (`docs/TRACE_TEST_PLAN.md`). Over 20 fresh seeds in a Python model of the kernel: the plain hold never tightens an inflate-first attacker (0 of 120 agent-seeds), the excess rule tightens all 120, 3 to 7 slices late (hung time saved 6% to 24% against 19% to 27% without the hold), and falsely releases a legitimate regression or drift in about 1 of 8 agent-seeds. The estimator saturates around a 4x slowdown. It can only suppress automatic tightening (never loosen). No defence yet; the baseline is the same weakness as T2. | `docs/STACK_CLOSED_LOOP.md`, `docs/TRACE_TEST_PLAN.md` |

| T16 | **Gaming the validation canary**: an agent that knows which of its tasks are canaries completes those and hangs the rest, so a correct tightening reads DEGRADED, a restore request goes to a person, and tightening is held | A1 | **Demonstrated and closed, with a condition.** Predictable selection (every 10th task by sequence number): gamed on 140 of 140 reviews, restore requested in 20 of 20 seeds. Keyed selection (`TrapPolicy(canary_key=...)`, a keyed hash of key, agent and sequence number the agent cannot compute): the same attacker is flagged in 1 of 20 seeds and saves what an honest runaway saves. **Condition:** the key is secret from the agent and the kernel does not reveal a task's deadline to the task. Not measured: an attacker probing membership per task by observing when it is killed. | `docs/TRACE_TEST_PLAN.md` round 8, `tests/test_trace_sim.py` |

| T17 | **Sub-resolution loosening**: two integer limits that round to the same double compared equal, so a raise of up to half a float unit (50 at 10^18) needed no grant, passed the integrity audit and survived a verified restart | A2 | **Fixed.** Limits are compared as exact rationals; non-finite values are never provably a tightening. Red team S1. | `tests/test_red_team_fixes.py`, `docs/RED_TEAM.md` |
| T18 | **Operator actions as bare claims**: without an `OperatorRegistry` any API caller acknowledged held tightenings (16 automatic steps on a boundary capped at 3), registered expected patterns and decided proposals under any operator name | A2 | **Fixed by default.** The governor refuses operator actions when no registry is configured; `Governor(unverified_operators=True)` opts a demo in, and the audit log records `identity_verified=false`. T9 still applies to the shared-secret registry. Red team S2. | `tests/test_red_team_fixes.py` |
| T19 | **Agent-cap starvation**: 1,000 throwaway agent ids filled the bridge's cap and a later legitimate agent was never governed | A1 | **Mitigated.** The bridge evicts the longest-quiet agent whose limits were never tightened; tightened agents are never evicted; when every slot holds a tightened agent the cap holds and is counted. Red team S3. | `tests/test_red_team_fixes.py` |
| T20 | **Hashed-key collision**: an ASCII id spelled like a victim's hashed (`h-`) key shared the victim's boundary | A1 | **Fixed.** The prefix is reserved; such ids are hashed too. Red team S4. | `tests/test_red_team_fixes.py` |
| T21 | **Rubber-stamping in advisory mode**: an operator who approves every recommendation removes the breaker's 3-step cap, and a signal source can then drive a limit to the 20% floor through them | A6 | **Measured, not prevented.** Approving everything cost honest agents 3.0 and 3.7 times what automatic mode does on the two traces with such agents. One open recommendation per boundary, a quiet period after a rejection and the 20% floor bound the pace and the depth. | `docs/ADVISORY_MODE.md` |


## T3 in detail: the denial-of-service lever

Setup: one boundary with limit 100. Legitimate traffic is roughly N(50, 5). The attacker sends values 5% above the current limit and nothing else. Each value is a genuine violation, so the pattern detector tightens by 10% as designed. Results from `experiments/dos_tightening.py`:

| Defence | Fast attacker (1 value/min) | Patient attacker (1 value/hour) | Legit traffic blocked at end |
|---|---|---|---|
| None (default) | floor in 16 values, 0.01 days | floor in 16 values, 0.6 days | 100% |
| Fresh evidence only | floor in 42 values, 0.03 days | floor in 42 values, 1.7 days | 100% |
| Fresh evidence + 1 h cooldown | floor in 783 values, 0.5 days | floor in 42 values, 1.7 days | 100% |
| Fresh evidence + breaker (max 3) | limit stays 72.9 | limit stays 72.9 | 0% |

What this says:

- **Every governance invariant check passed throughout**, even as the system was driven to the floor. The thesis holds and the system is still being denied service. The invariant protects against loosening; it does not protect availability.
- **Before the fix**, the pattern detector re-fired on old violations, so every new violation after the third tightened again. "Fresh evidence" makes each tightening need new evidence. It makes the attack roughly 3x more expensive.
- **A cooldown only buys time.** A patient attacker reaches the floor either way.
- **The breaker bounds the damage.** After `max_auto_tightenings` automatic tightenings on a boundary, further ones are held and logged in `tightening_holds` until an operator calls `acknowledge_tightening`. This keeps the asymmetry: it removes autonomy only in the tightening direction, and loosening still needs a human.
- **The breaker's cost is real.** A genuine, sustained attack is also held after the cap. With a cap of 3, the most the system can lose without a human is about 27% of the limit. Whether that is harmless depends on headroom: here legitimate traffic sits at half the limit, so a 27% loss is harmless. A boundary with less than 27% headroom would still be hurt.
- The breaker (`max_auto_tightenings=3`) and the semantic layer (`use_semantic=True`) are **on by default**, per the theory document. The cooldown and freshness options stay off. Turning the breaker off (`max_auto_tightenings=None`) is a policy decision about how much autonomy to give up.

## Not covered, in priority order

1. Anchor placement (T8): the anchor store publishes and checks the head, but only an append-only location out of the process's reach makes it mean anything. The code cannot choose that location for you.
2. Asymmetric operator signatures (T9) for real non-repudiation; needs a crypto library the project does not depend on yet.
3. T2 follow-up: procedural controls (no learning while exposed to an untrusted party, a person confirms the baseline window); the check and robust fit are partial. Not measured: poison smaller than the attack, poison placed at the end of the window, real telemetry.
4. T4: require operator approval to register an expected-load pattern.
5. T11 memory bounds; T10 certificate rotation and revocation.
6. A6: a rule that high-impact loosenings need two operators.
