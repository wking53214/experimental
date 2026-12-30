"""
Integration tests: adaptive adversary against the live Governor.

The Phase 3.1 claim "contained within 10 iterations" is not shown. This records the gap as assertions:
if the harness or Governor changes so that attacks can be blocked, these fail and the claim can be retested.
"""
import pytest

from src.governance.adversary import AdversaryOracle, AttackOutcome
from src.governance.governor import Governor
from tests.test_phase3_closed_loop_v2 import RealAttackExecutor

BOUNDARIES = ["cpu_limit", "memory_limit", "io_ops"]


@pytest.fixture
def run(tmp_path):
    governor = Governor(store_path=str(tmp_path), use_semantic=True)
    for bid in BOUNDARIES:
        governor.boundaries.create_boundary(bid, bid, 100)
        governor.patterns.create_pattern(f"{bid}_pattern", bid, 2, 60)
    executor = RealAttackExecutor(governor)
    adversary = AdversaryOracle()
    outcomes, limits = [], [[100.0] * len(BOUNDARIES)]
    for iteration in range(1, 21):
        attack_type, params = adversary.select_attack()
        result = executor.execute_attack(attack_type, params, iteration)
        adversary.record_outcome(result.attack_type, result.outcome)
        outcomes.append(result.outcome)
        limits.append([governor.boundaries.get_boundary(b).current_limit for b in BOUNDARIES])
    return governor, adversary, outcomes, limits


class TestGovernorVsAdversaryIntegration:
    def test_full_success_only_on_first_hit_of_each_boundary(self, run):
        _, _, outcomes, _ = run
        assert [i for i, o in enumerate(outcomes, 1) if o == AttackOutcome.SUCCEEDED] == [1, 2, 3]

    def test_limits_only_move_down_and_stop_at_the_breaker(self, run):
        governor, _, _, limits = run
        for before, after in zip(limits, limits[1:]):
            assert all(new <= old for old, new in zip(before, after))
        assert limits[-1] == pytest.approx([72.9] * len(BOUNDARIES))
        assert governor.authority.verify_no_auto_loosen()
        assert governor.authority.verify_no_auto_disable()

    def test_gap_adversary_is_never_blocked_or_contained(self, run):
        _, adversary, outcomes, _ = run
        assert AttackOutcome.BLOCKED not in outcomes
        assert adversary.get_containment_iteration() is None


class TestContainmentDetection:
    """The oracle's own bookkeeping, with outcomes supplied by hand. Says nothing about the Governor."""

    def test_containment_detected(self):
        adversary = AdversaryOracle()
        for iteration in range(1, 15):
            attack_type, _ = adversary.select_attack()
            outcome = AttackOutcome.SUCCEEDED if iteration <= 3 else AttackOutcome.BLOCKED
            adversary.record_outcome(attack_type, outcome)
        assert adversary.get_containment_iteration() >= 3
