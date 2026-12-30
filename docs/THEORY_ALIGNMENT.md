# Theory Alignment

Status of each claim in the theory documents (`p3-2-governance-research/docs/white-paper-v1.md`
and `ARCHITECTURE.md`) against this prototype. Tests named here live in
`tests/test_theory_alignment.py` unless noted.

| Theory claim | Status | Where |
|---|---|---|
| Tightening is automatic; loosening needs an operator grant | Implemented | `authority.py`, `boundary.py` (grant check) |
| Disabling needs two humans | **Not implemented.** No disable path exists in the code, so a two-person rule would have nothing to guard. | — |
| Operator decisions are logged to the audit trail | Implemented | `governor.apply_operator_decision` writes to `ImmutableFileStore` |
| Dampening and circuit breaker against cascading tightening | Implemented, **on by default**. `max_auto_tightenings=3` holds automatic tightenings after 3 of them until an operator calls `acknowledge_tightening`. Turn off with `None`. A cooldown and a freshness check (`tighten_cooldown_s`, `require_fresh_evidence`) are available but off by default. | `governor.py`, `tests/test_tightening_limits.py` |
| Interpretation layer: violations are classified before tightening | Implemented, **on by default**. Violations inside an expected-load range that an operator registered do not drive tightening; a range registered directly on the classifier is ignored (`strict_patterns`). With nothing registered, behavior matches the unlayered path. | `workload.py`, `governor.py` |
| Validation layer: adaptations judged against an independent signal | Partial. `Governor.review_effectiveness` runs the registered validator. Without a validator the result is UNKNOWN, so the layer does nothing until someone supplies an independent signal. | `governor.py`, `validation.py` |
| Rollback on degradation | Implemented, with the loosening gate. A DEGRADED outcome triggers a rollback. A rollback that loosens is queued for a human, never applied automatically. | `review_effectiveness`, `rollback.py` |
| Held tightenings are visible to a human | Implemented. `Governor.list_holds` lists boundaries waiting on an acknowledgement, and `GET /proposals/pending` returns them under `holds`. Acknowledging is a library call (`acknowledge_tightening`); the HTTP demo has no endpoint for it. | `governor.py`, `scripts/adjudication_server.py` |
| Access isolation (code cannot read learning summaries) | **Not implemented.** This is a library running in one process, so nothing stops in-process code from reading state. | — |
| Real-time stream, PostgreSQL/TimescaleDB, Kafka, Flink | **Not implemented, deliberately.** The prototype is in-process with a file-backed audit store. The theory's own sec. 8 lists these as technology choices, not the core claim. | — |
| Effectiveness score is defined | Defined for deadline tightenings only, in one currency (time per task): benefit is the share of tasks trapped at the original deadline times the cut, cost is the share newly killed under the tightened deadline times that deadline; the verdict is categorical on the confidence bounds of the two. Not defined for token or memory caps, where the first trace replay found no benefit to measure. | `integrations/stack_traps.py` (`_review_if_due`) |

## Known remaining gaps

- The validation layer is only as good as the validator a boundary is given.
- The breaker and the interpretation layer are on by default. `main`'s reference experiments were run with the breaker off and are pinned to that setting (see `scripts/run_multiseed.py` and `tests/test_phase5_long_term_stability.py`).
- The breaker counts tightenings. Cooldown and freshness are separate, optional limits; a slow steady attack can still shrink a boundary over time.
- Operator identity is self-asserted in the HTTP demo (see `LIMITATIONS.md`).
