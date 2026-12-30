# Self-Hardening Governance Architecture

[![CI](https://github.com/wking53214/experimental/actions/workflows/ci.yml/badge.svg)](https://github.com/wking53214/experimental/actions/workflows/ci.yml)

Experimental research prototype for **asymmetric adaptive authority** in adaptive systems.

## Role Within ≡TACK

≡TACK is the same family that the rest of this README calls STACK ("STACK kernel", "STACK-Kernel").

- **What it is.** A research prototype of "asymmetric adaptive authority": a system may tighten its own limits automatically, but only a named human operator may loosen them, through a single-use grant. Not production-ready.
- **Authority matrix.** It implements its own policy model, enforcement of its limits inside the adaptive loop (`src/governance/authority.py`), a hash-chained audit log, and an optional operator registry. It does not authenticate operators beyond that registry, and the research findings (detection rates, false-alarm results) are measurements of this prototype, not guarantees.
- **Does not own.** The STACK kernel's hard preemption (this is the adaptation half of the kernel's P3.2 proposal per `docs/STACK_FIT.md`), DGK (a separate repository; this one only governs DGK's health limits through `integrations/dgk_governed.py`), or any production deployment (`docs/DEPLOYMENT_CHECKLIST.md` lists what an operator must decide).
- **Depends on.** See `requirements.txt`. DGK and CNS are optional.
- **Depended on by.** Declared, not verified: STACK-Kernel's `crates/stack-p3-2/src/governed_limits.rs` opens by saying it reads limits from `scripts/adjudication_server.py` over HTTP (read on GitHub 2026-12-09; the Rust build was not run here, so this is a declared consumer, not a checked one).
- **Fail behavior.** Tightening is automatic and loosening is human-gated by design. One of the repository's own measurements says false alarms alone drove every machine to the breaker cap in its integrated test (Phase 13, `docs/PHASE_13_REPORT.md`), so tightening-only automation can over-restrict. The scorecard now has ten criteria, not six. Run with DGK installed it reports 7 passing and 3 failing (criteria 3, 4 and 10); without DGK it reports 6 passing, 3 failing and criterion 9 not measured (EXECUTED 2026-11-18, `python -m experiments.scorecard`; same counts on 2026-11-19 at `1143060`). The first six were committed before they were scored (commit `63a5e5b`, then `7cc034b`, VERIFIED from git); 7 to 9 were added afterwards as test-based criteria; for criterion 10 the repository's own red-team record (`docs/RED_TEAM.md`, finding P1) says predictions, code and data went into one commit.

## Core thesis

Systems can autonomously *increase* constraints when evidence of boundary pressure emerges, but **no observation generated inside the adaptive loop may grant authority to reduce or disable constraints**.

What the evidence supports, after thirteen phases and twenty-six rounds of experiments: the one-way ratchet holds (automation never loosens, every change is attributable, limits survive restarts and outside signals), and tightening within a fixed budget on enforcement events catches runaways and bounded attackers. What it does not support: that the system can judge on its own *when* a limit should come down. Statistical detection cries wolf on real telemetry and trap counts cannot tell a legitimately slow agent from a mild runaway, so the project claims **bounded autonomy with human-gated loosening and validated tightening** (criterion 10 in [docs/SUCCESS_CRITERIA.md](docs/SUCCESS_CRITERIA.md), which currently fails; see the note below), not self-governing limits. Head to head with a two-way adaptive limiter on the same attackers, the ratchet's safety for honest agents comes from its cap and its drift hold, and the one-way rule's own contribution is narrow: an attacker cannot wait out a recovery and get its budget back. See [docs/STATUS.md](docs/STATUS.md).

**Note (STACK-README-01 Phase 2 review, 2026-11-18; re-checked 2026-11-19 at `1143060`).** Two things in the paragraph above are behind the repository's own record:

1. Criterion 10, the criterion named for "validated tightening", **fails** on the scorecard. It fails part (d), how fast a wrong tightening is confirmed (54 of 128 within 6 slices, 80% needed), and passes its other parts (`docs/SUCCESS_CRITERIA.md`; EXECUTED 2026-11-18 with `python -m experiments.scorecard`, same result on 2026-11-19 at `1143060`). So validated tightening is the claim under test, not an established result.
2. The last sentence predates rounds 12 to 15, which narrowed it further: `docs/STATUS.md` says the "direction matters" claim is withdrawn; round 14 puts the one-way rule's measured value at about 3 points of hung time on one patient attacker, bought with 254 operator decisions per 500 program-runs instead of none (`docs/TRACE_TEST_PLAN.md`); and round 15 found it worth at most 3.3 points anywhere in its sweep.

## Design Analogy

Modeled after **asymmetric building codes**: the system may *tighten* limits when stress is evidenced; only a human may *loosen* them.

| Code | Meaning |
|------|---------|
| `AuthorityModel` | Sole gate for system auto-approval |
| `TIGHTEN` | Auto-approve allowed |
| `LOOSEN` / `DISABLE` | Human review required |
| `AdaptiveAnomalyDetector` | Multi-signal stress scoring |
| Registered expected patterns | Work permits (anti-spoof) |
| 20% usability floor | Minimum operable capacity |

See [ELEGANT_AUDIT.md](ELEGANT_AUDIT.md) for architectural defects and beautification notes (Elegant framework).

## Status

- **1197 tests passing** with CNS v4.5.1 (`requirements-cns.txt`) and DGK `main` installed, 0 failed, 0 skipped (EXECUTED 2026-12-28, Python 3.13; it was 1084, 1114, 1127 and 1134 earlier that day, 1012 on 2026-12-09 at `74c88d5`, 1011 on 2026-11-30 at `6c21b50`, Python 3.12; the count includes the eight secure-mode tests added 2026-11-19) (Phases 1-13, including the Phase 9 detection research); CI runs on Python 3.11 and 3.12. The suite has no skips: `conftest.py` fails the run on one. Without CNS and DGK, 809 run (EXECUTED 2026-12-09 at `74c88d5`, Python 3.13, 0 failed), and `scripts/run_all_tests.sh` names the two modules it leaves out (157 CNS connector tests, 46 DGK tests) instead of skipping them. EXECUTED 2026-11-19 at `1143060`, Python 3.12, one fresh environment per run: 800 passed with `requirements.txt` only, through `scripts/run_all_tests.sh`; 1003 passed on 2026-11-19 with CNS v4.0.0 and DGK `main` (`1b2fdb8`) installed; 0 failed and 0 skipped in both. Re-run 2026-11-30 with CNS v4.4.0: 1011 passed, which is what `requirements-cns.txt` pinned until 2026-12-23 (v4.5.1 until 2026-12-30, v5.0.0 now; v4.3.0 gave the same result). Not run by the author: Python 3.11. CI (`.github/workflows/ci.yml`) runs on every push and pull request to `main`: the suite on Python 3.11 and 3.12 without the optional packages and again with CNS, and the DGK tests on Python 3.11 against two pinned DGK commits; see the Actions page.
- Multi-seed protocol (`scripts/run_multiseed.py`; reference results at N=200 in `results/multiseed_summary.md`): diurnal false positives 0.9% (95% interval 0.7% to 1.1%); detection of an obvious spike (about 50 standard deviations) 95.3% (93.5% to 96.5%), which is at the 95% target but not shown to clear it; detection of weaker spikes (6 to 12 standard deviations) 84% (81% to 86%); slow ramp 100%. These test the single-metric detector, not the multi-metric one, and not adaptive attackers: see [PHASE9_EXPERIMENT_RESULTS.md](PHASE9_EXPERIMENT_RESULTS.md) for evolved-attacker results (partial detection). The endurance and late-success experiments give identical results on every seed. These reference numbers were measured with the tightening limit off (`max_auto_tightenings=None`), and the script pins that setting; the limit is on by default.
- Core invariant: raising a limit requires a single-use grant issued by the authority when a named operator approves, checked against the boundary's actual limit; the integrity check audits stored version history; rollbacks that loosen are gated like any other loosening. An observation-only attacker never raised a limit in fuzzing (`tests/test_invariant_attacks.py`). This guards against bugs and API misuse, not against malicious code in the same process (see `docs/LIMITATIONS.md`).
- Accountability: every authority decision, boundary change and breaker event is written to a hash-chained audit log (`src/governance/audit_log.py`; `Governor(audit_path=...)`, `GET /audit`), and `Governor(operators=OperatorRegistry)` makes a loosening, rollback or breaker acknowledgement require the operator's own credential. The log makes tampering *evident*, not impossible: a full rewrite verifies unless you compare against an anchor stored out of the governor's reach. Operator credentials are shared secrets, not signatures. See [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) (T8, T9).
- Baseline poisoning (T2) is measured: an attacker present while the baseline is learned can cut later detection sharply (5% contamination: 2 sd detection from 100% to 13%-36%). A baseline check and a robust fit help at light-to-moderate contamination and are blind to heavy contamination and variance inflation; see [docs/BASELINE_POISONING.md](docs/BASELINE_POISONING.md). The generative default has no clean baseline window unless `Governor(baseline_check_at=N)` is used.
- Phase 13 (integrated system test, [docs/PHASE_13_REPORT.md](docs/PHASE_13_REPORT.md)): streaming 12 real machines through the whole closed loop, false alarms alone (2%-12%, median 6%) drove every machine to the breaker cap within 8,000 steps (all unjustified), and to the 20% floor with the breaker off. The system cannot yet run unattended on real many-metric telemetry. Found and fixed: a 30-metric warmup defect and audit-log flooding while held; spoofed expected-load patterns (T4), fixed by default since 2026-12-30 (`strict_patterns`).
- Scorecard against pre-registered success criteria ([docs/SUCCESS_CRITERIA.md](docs/SUCCESS_CRITERIA.md); `python -m experiments.scorecard`): 4 of 6 pass, 2 fail at the first scoring on 2026-10-08. Four criteria were added later, so the command now prints ten rows: 7 pass and 3 fail with DGK installed, or 6 pass, 3 fail and 1 not measured without it (EXECUTED 2026-11-18; same counts on 2026-11-19 at `1143060`). The later four: 7 restart never loosens (pass), 8 signals never loosen (pass), 9 stack integrations work (pass with DGK installed), 10 bounded autonomy with validated tightening (**fail**). Of the first six, passing: safety (not falsified within the threat model), detection no worse than a plain baseline (matches it, does not beat it), a 43% cut in admitted attack usage versus a static limit (bounded by the breaker cap; a perfect human does better on sustained attacks), poisoning survivable with the opt-in trimmed fit. Failing: no unjustified tightenings on real telemetry, and responding to real anomalies before the breaker is spent. Limits are durable when `Governor(audit_path=...)` is set (T13 fixed): they are rebuilt from the verified audit log at startup, and a log edited so that its hashes no longer agree stops startup ([docs/DURABLE_STATE.md](docs/DURABLE_STATE.md)). A log cut short, or rewritten in full with fresh hashes, starts normally and brought back the looser limit in a run here, unless `Governor(anchor_store=...)` is set, in which case both were refused (EXECUTED 2026-11-18). An anchor file on the same host under the same user adds nothing (`src/governance/anchor.py`). What is distinctive and what is not: [docs/POSITIONING.md](docs/POSITIONING.md).
- Bring your own monitoring ([docs/INTEGRATION.md](docs/INTEGRATION.md)): `propose_tightening`, `request_loosening` and `boundary_status` (Python, or `POST /signals/tighten`, `POST /signals/loosen-request`, `GET /boundaries/<id>` over HTTP with per-source credentials) let any external monitor drive the limits. It reuses the floor, circuit breaker, cooldown and audit log, supports retry-safe `idempotency_key`s that survive a restart, and cannot raise a limit whatever it is sent. A source credential can do nothing else. A runnable standard-library example is `examples/external_monitor.py`.
- Current status in one page: [docs/STATUS.md](docs/STATUS.md). Fit with the rest of the repository library ([docs/STACK_FIT.md](docs/STACK_FIT.md)): this is the adaptation half of the STACK kernel's P3.2 proposal. Built: `integrations/dgk_governed.py` (DGK's hardcoded health limits become governed boundaries, tested against the real DGK in CI), `integrations/stack_traps.py` (STACK trap events become per-agent tightening signals, with optional rate and drift rules), and a Rust client in STACK-Kernel (`stack-p3-2`) that reads the governed deadline; closed-loop results with simulated durations are in [docs/STACK_CLOSED_LOOP.md](docs/STACK_CLOSED_LOOP.md), and pre-registered trace replays (three synthetic traces through the kernel, then 20 fresh seeds per roster through a Python model of the kernel held to the kernel's own decisions) in [docs/TRACE_TEST_PLAN.md](docs/TRACE_TEST_PLAN.md): the recommended trap policy catches every runaway and every inflate-first attacker on every seed, saves 6-26% of hung time, and still tightens agents whose natural tail sits above the 1% rule, agents slow from their first task, and about 1 in 8 legitimate regressions late and cheaply; it did not meet its own robustness bar. Running DGK's real code with hostile telemetry found real defects (a NaN was committed and corrupted its statistics; infinities and large negatives raised), now fixed in DGK ([integrations/DGK_FINDINGS.md](integrations/DGK_FINDINGS.md)). Not done: token and memory limits are not enforced by the kernel, the C++ headers read nothing, and nothing has run on real traffic.
- Multi-metric detection defaults to the **generative-only** pipeline (`Governor(detection="generative")`); the hybrid is opt-in (`detection="hybrid"`). The default was switched from hybrid because the hybrid does not beat plain baselines and, on real 30-metric telemetry (SMD), its traditional layer alarms on about 99.9% of steps (scaling its rule did not fix it). Even the generative default false-alarms about 7% of steps on unseen real machines, so it is not yet fit to act on unattended: see [docs/BASELINE_COMPARISON.md](docs/BASELINE_COMPARISON.md). Operator LOOSEN adjudication + HTTP demo (see known issues in `docs/LIMITATIONS.md`). Threat model and the tightening denial-of-service result: [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).
- Draft manuscript under `docs/PAPER_DRAFT.md`

## Quick start

```bash
pip install -r requirements.txt
bash scripts/run_all_tests.sh   # or ./scripts/run_all_tests.sh

python scripts/run_multiseed.py --seeds 10
python scripts/adjudication_server.py   # http://127.0.0.1:8765
```

**Know the demo server's defaults before you start it (EXECUTED 2026-11-18).** With no token set it listens on 127.0.0.1 only and every endpoint is open: any program on the same machine can create a limit, file a loosening request and approve it under any name it types. In a run here a caller raised a limit from 100 to 500 that way, and the audit log recorded `identity_verified: false`. With one shared `ADJUDICATION_TOKEN`, every holder of that token can decide as any `operator_id`: the same token approved one request as "alice" and the next as "bob". Only `ADJUDICATION_OPERATOR_TOKENS=alice=...,bob=...` ties a decision to one person's own credential (a token used under another name was refused with 403). Without `ALLOW_PUBLIC_BIND=1` the server binds only to a loopback host (`localhost` or a `127.x` address) and refuses any other `ADJUDICATION_HOST` with exit 2, including an empty value, `0`, a LAN address or a hostname (`tests/test_adjudication_bind.py`). `::1` also passes the check, but the server listens on IPv4 only, so with `::1` or `[::1]` it stops with `socket.gaierror` (EXECUTED 2026-12-10). Before this was fixed, only `0.0.0.0`, `::` and `[::]` were refused, so an empty value or `0` listened on all interfaces and a LAN address bound without the flag (EXECUTED 2026-12-10 at `1f81db5`). With the flag and no token set, the server is open to every machine that can reach it; its startup warning says so and no longer says "loopback only". TLS and a Unix socket are off unless configured (see the table below); without them tokens travel in the clear, and secure mode refuses a non-loopback bind without TLS. **Secure mode.** `ADJUDICATION_SECURE_MODE=1` makes the server refuse to start (exit 2, each missing item named) unless `ADJUDICATION_OPERATOR_TOKENS` (each token long enough for the registry), `ADJUDICATION_AUDIT_LOG` and `ADJUDICATION_ANCHOR_FILE` are set and the anchor is not the audit log's own file. With them set, the server publishes the log's head to the anchor file after every write (`FileAnchorStore`) and refuses to start if the log was rewritten, truncated or deleted (EXECUTED 2026-11-19: a boundary created with Alice's token wrote one audit line and one anchor line; a call with no token was refused). Without the switch the server stays in demo mode and says so at startup. The anchor file only protects the log if it lives where the server's own account cannot rewrite it (`docs/DEPLOYMENT_CHECKLIST.md`). The library is stricter than the demo: `Governor()` with no `OperatorRegistry` refuses every operator decision unless `unverified_operators=True` is passed, which the demo server does when no operator tokens are set.

**Environment variables.** All read by the code (INSPECTED 2026-12-09); the demo server's defaults and secure mode are described above.

| Variable | Read by | Meaning |
|---|---|---|
| `ADJUDICATION_TOKEN` | `scripts/adjudication_server.py` | One shared token for every endpoint; any holder may decide as any operator |
| `ADJUDICATION_OPERATOR_TOKENS` | same | `name=token,name=token`: one credential per operator |
| `ADJUDICATION_SOURCE_TOKENS` | same | `name=token,...`: machine sources that may only send tightening signals and loosening requests |
| `ADJUDICATION_SECURE_MODE` | same | `1` makes the server refuse to start unless the secure-mode items are set |
| `ADJUDICATION_AUDIT_LOG`, `ADJUDICATION_ANCHOR_FILE` | same | Audit log path and the separate anchor file |
| `ADJUDICATION_ADVISORY`, `ADJUDICATION_ADVISORY_MUTE_S` | same | `1`: tightenings are recommended to an operator, never applied automatically ([docs/ADVISORY_MODE.md](docs/ADVISORY_MODE.md)); quiet seconds after a rejection (default 86400) |
| `ADJUDICATION_UNIX_SOCKET`, `ADJUDICATION_UNIX_SOCKET_MODE` | same | Serve on this Unix socket (no TCP unless a port is given too); file mode, `600` by default, never open to every user |
| `ADJUDICATION_TLS_CERT`, `ADJUDICATION_TLS_KEY`, `ADJUDICATION_TLS_CLIENT_CA` | same | HTTPS instead of HTTP on the TCP listener; the CA makes client certificates mandatory |
| `ADJUDICATION_HOST`, `ADJUDICATION_PORT` | same | Bind address (default `127.0.0.1`) and port (default the first argument, else `8765`) |
| `ALLOW_PUBLIC_BIND` | same | `1` allows binding to any host that is not loopback; without it every non-loopback `ADJUDICATION_HOST` (including an empty value, `0` or a LAN address) is refused |
| `QUANTILE_METHOD` | `experiments/stack_trace_sim.py` | numpy percentile method for the sensitivity check (default `kernel`) |
| `GOVERNED_WORKLOAD_BIN` | `experiments/stack_closed_loop.py`, `experiments/stack_trace_replay.py` | Path to the Rust `governed_workload` example binary (the default is a path on the author's machine) |
| `STACK_SHADOW_LOG` | `tools/shadow/shadow_hook.py`, `shadow_watcher.py`, `shadow_report.py` | Call log path (default `~/.stack_shadow/calls.jsonl`); also read by `advise.py` |
| `STACK_SHADOW_SAMPLES` | `tools/shadow/shadow_watcher.py`, `shadow_report.py` | CPU sample log path (default `~/.stack_shadow/samples.jsonl`) |

`examples/external_monitor.py` takes three positional arguments: the server's base URL, a source token and a boundary id (EXECUTED 2026-12-09: with none it stops with a `ValueError` on the unpacking line). Its header shows a matching server command.

## Key modules

| Path | Role |
|------|------|
| `src/governance/governor.py` | Main loop, multi-metric ingest (generative by default), adjudication API |
| `src/governance/anomaly_detector.py` | Multi-signal adaptive anomaly detection |
| `src/governance/workload.py` | Anti-spoof semantic classification |
| `src/governance/phase9_integration.py` | HybridDetectorPipeline (opt-in), GenerativePipeline (default) |
| `src/governance/authority.py` | TIGHTEN auto / LOOSEN human-gated |
| `src/governance/grant.py`, `boundary.py`, `proposal.py`, `principle.py` | Single-use grants, versioned limits, adaptation proposals, immutable principles |
| `src/governance/audit_log.py`, `anchor.py`, `store.py` | Hash-chained audit log, its anchor store, the immutable event store |
| `src/governance/operators.py`, `signals.py` | Operator registry; signal interface for outside monitors |
| `src/governance/multivariate.py`, `calibrated_detector.py`, `baseline.py`, `baseline_check.py` | Generative and calibrated detectors, baseline reasoning and contamination check |
| `src/governance/phase9c_evolutionary.py`, `phase9d_concept_drift.py`, `phase9e_precursors.py`, `phase9f_temporal.py` | Phase 9 research modules: evolutionary adversary, concept drift, attack precursors, temporal shift |
| `src/governance/adversary.py`, `pattern.py`, `rollback.py`, `validation.py`, `metrics.py`, `config.py`, `event.py` | Adversary oracle, pattern detection, rollback, post-adaptation validation, metrics, configuration, event types |
| `src/governance/cns_connector.py` | Optional CNS digest connector (see below) |
| `integrations/dgk_governed.py`, `integrations/stack_traps.py` | DGK and STACK-Kernel adapters |

## Documentation

| Doc | Description |
|-----|-------------|
| [ELEGANT_AUDIT.md](ELEGANT_AUDIT.md) | Elegant framework audit + defects |
| [docs/PHASE_13_REPORT.md](docs/PHASE_13_REPORT.md) | Latest phase report |
| [PHASE_12_COMPLETION_REPORT.md](PHASE_12_COMPLETION_REPORT.md) | Phase 12 report |
| [docs/PAPER_DRAFT.md](docs/PAPER_DRAFT.md) | Draft manuscript prose |
| [docs/FIGURES.md](docs/FIGURES.md) | Mermaid architecture diagrams |
| [docs/openapi-adjudication.yaml](docs/openapi-adjudication.yaml) | OpenAPI for demo HTTP API |
| [docs/REPRODUCIBILITY.md](docs/REPRODUCIBILITY.md) | Environment and commands |
| [docs/DEPLOYMENT_CHECKLIST.md](docs/DEPLOYMENT_CHECKLIST.md) | What an operator must decide before this runs anywhere real |
| [docs/TRACE_TEST_PLAN.md](docs/TRACE_TEST_PLAN.md) | Pre-registered trace replays: predictions, results, changes made after seeing results |
| [RESEARCH_SUMMARY.md](RESEARCH_SUMMARY.md) | Research summary of the self-hardening governance architecture |
| [docs/THEORY_ALIGNMENT.md](docs/THEORY_ALIGNMENT.md) | Theory alignment |
| [docs/ROUND23_ARCHITECTURE_PROPOSAL_v1.md](docs/ROUND23_ARCHITECTURE_PROPOSAL_v1.md) | Earlier save of the Round 23 architecture proposal (v2 is the latest) |
| [docs/ROUND23_ARCHITECTURE_PROPOSAL_v2.md](docs/ROUND23_ARCHITECTURE_PROPOSAL_v2.md) | Round 23 architecture proposal, latest save |

## Phase index

| Phase | Focus | Reports |
|-------|--------|---------|
| 1–2 | Core loop, immutability, semantic layer | [PHASE_1_EXIT](docs/PHASE_1_EXIT.md), [PHASE_2_SPECIFICATION](docs/PHASE_2_SPECIFICATION.md) |
| 3 | Adaptive adversary, closed-loop containment | [PHASE_3_SPECIFICATION](PHASE_3_SPECIFICATION.md), [PHASE_3_1_EXIT_REPORT](PHASE_3_1_EXIT_REPORT.md), [PHASE_3_6_COMPREHENSIVE_REPORT](PHASE_3_6_COMPREHENSIVE_REPORT.md), [PHASE_3_COMPLETE_EXIT_REPORT](PHASE_3_COMPLETE_EXIT_REPORT.md) |
| 4–5 | Scale, cascade, endurance | none in this repository |
| 6 | Semantic evasion | none in this repository |
| 7–8 | Generative adversary, anomaly scoring, metrics pipeline | [PHASE_7_INTERIM_REPORT](PHASE_7_INTERIM_REPORT.md), [PHASE_7C_ANOMALY_DETECTOR_STATUS](PHASE_7C_ANOMALY_DETECTOR_STATUS.md), [SESSION_COMPLETION_SUMMARY](SESSION_COMPLETION_SUMMARY.md), [PHASE_7CD_COMPLETION_REPORT](PHASE_7CD_COMPLETION_REPORT.md) |
| 9 | Hardening to full suite green | [PHASE9_EXPERIMENT_RESULTS](PHASE9_EXPERIMENT_RESULTS.md), [PHASE_9A_REPORT](PHASE_9A_REPORT.md), [PHASE_9B_REPORT](PHASE_9B_REPORT.md), [PHASE_9C_REPORT](PHASE_9C_REPORT.md), [PHASE_9D_REPORT](PHASE_9D_REPORT.md), [PHASE_9E_REPORT](PHASE_9E_REPORT.md), [PHASE_9F_REPORT](PHASE_9F_REPORT.md), [PHASE_9_HARDENING_PROGRESS](PHASE_9_HARDENING_PROGRESS.md), [PHASE_9_COMPLETION_REPORT](PHASE_9_COMPLETION_REPORT.md) |
| 10 | Multi-seed, hybrid default (since changed to generative), adjudication, reproducibility | [PHASE_10_SPECIFICATION](PHASE_10_SPECIFICATION.md), [PHASE_10_COMPLETION_REPORT](PHASE_10_COMPLETION_REPORT.md) |
| 11 | Paper outline, CI, stochastic seeds, HTTP demo | [PHASE_11_SPECIFICATION](PHASE_11_SPECIFICATION.md), [PHASE_11_COMPLETION_REPORT](PHASE_11_COMPLETION_REPORT.md) |
| 12 | Draft prose, OpenAPI, figures, README polish | [PHASE_12_SPECIFICATION](PHASE_12_SPECIFICATION.md), [PHASE_12_COMPLETION_REPORT](PHASE_12_COMPLETION_REPORT.md) |
| 13 | Integrated system test on real telemetry and attack-and-tamper scenarios ([report](docs/PHASE_13_REPORT.md)) | [PHASE_13_REPORT](docs/PHASE_13_REPORT.md) |

## Optional CNS connection

This repository does not need CNS. It has no runtime dependency, nothing in it imports CNS when it loads, and `tests/test_cns_independence.py` checks this with CNS blocked. `src/governance/cns_connector.py` is the one place that knows CNS exists. Install it with `pip install -r requirements-cns.txt` (pins CNS v5.0.0); without CNS, asking for a digest raises `CnsNotInstalled` and nothing else changes.

It makes three records **bindable** with `cns.gate`: a limit state (`BoundaryVersion`), a limit change (the limit before and after, the direction those imply, and who or what asked) and an `AuthorizationDecision` (who decided and how). A CNS verdict then carries a `subject_digest`, and `binds(result, record)` says whether that verdict was issued against exactly that record.

**Binding records what a limit was. It grants nothing.** The thesis above is untouched: automation may only tighten, and only a named operator, through a grant from the `AuthorityModel`, may loosen. The connector only reads records; it never issues or consumes a grant and never changes a limit (a test scans it for exactly that), and a passing verdict bound to a record of a raise does not raise anything. `created_at` and the decision timestamp are left out of the bound content, because a restart rebuilds them from the audit log and a limit must keep its digest across a restart. Free-text reasons are bound as SHA-256 digests and never copied.

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 William N. King.
