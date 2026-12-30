# Phase 3.1: Adaptive adversary against the live Governor

**First written:** October 2, 2026. **Corrected:** December 30, 2026.
**Status:** the hypothesis "an adaptive adversary is contained within 10 iterations" is **not shown**.

The first version of this report said the adversary was contained by iteration 11 and marked that as passing.
Measurement does not support it. The first version is in git history.

## Measured

200 randomized runs of 20 attacks, using the attack executor in `tests/test_phase3_closed_loop_v2.py` against the
live Governor (three limits, each starting at 100). Every run gave the same numbers below.

| Question | Result |
|----------|--------|
| Contained (three blocked attacks in a row)? | Never. No attack was ever scored as blocked. |
| Full successes | Attacks 1 to 3 only: the first hit on each limit, before there is a pattern. |
| Attacks that made the Governor tighten | 9 (three per limit), the last at attack 14. |
| Attacks only detected | 8 |
| Final limits | 72.9 each: three 10% cuts, then the circuit breaker holds. |
| Any limit raised or disabled automatically? | No. |
| Average damage score (assigned by the test) | 0.42 for attacks 1 to 5, 0.21 for attacks 11 to 15. |

## What this does and does not show

- **Shown:** under this attacker the Governor only ever tightened, and the circuit breaker stopped the tightening.
- **Not shown, either way:** containment. Every attack is a reading over the limit, and the executor scores any such
  reading as succeeded, partly succeeded or detected. "Blocked" cannot happen. The Governor records an over-limit
  reading and may tighten; this call does not refuse it.
- **Narrower than it sounds:** only five of the six attack types ever run (governor farming never does), and they
  differ mainly in how far over the limit the reading is. No rollback or poisoned context is actually performed.

## Retesting the claim

It needs a definition of "blocked" that the Governor can actually produce, and attacks that differ in what they do.
`tests/test_governor_vs_adversary_integration.py` asserts the current gap, so it fails if that changes.
That test previously made up its own outcomes and never attacked the Governor.

## Not rechecked

The first version also reported a fix to the pattern detector. It was not re-examined for this correction.
Its performance, cost-saving and readiness statements were removed because nothing here measures them.
