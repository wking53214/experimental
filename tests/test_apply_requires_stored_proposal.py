"""A proposal the governor never stored cannot be applied (history sweep DR-G9-005).

apply_approved_proposal used to fall back to the caller's own object when the proposal store had no entry for its
id, so a decision recorded for an id was enough to apply whatever value the caller's object carried."""
import time

import pytest

from src.governance.governor import Governor
from src.governance.proposal import AdaptationDirection, AdaptationProposal, ProposalStatus


def _unstored(boundary_id, current, proposed):
    return AdaptationProposal(
        proposal_id="never-stored", boundary_id=boundary_id, source_evidence=[], current_value=current,
        proposed_value=proposed, reason="forged", direction=AdaptationDirection.TIGHTEN,
        status=ProposalStatus.APPROVED, created_at=time.time())


def test_an_unstored_proposal_with_an_approving_decision_is_refused(tmp_path):
    gov = Governor(store_path=str(tmp_path / "store"), use_semantic=False)
    gov.boundaries.create_boundary("cpu_limit", "cpu_percent", 80)
    forged = _unstored("cpu_limit", 80, 70)
    gov.authority.authorize_proposal(forged)          # the authority decides on the id alone
    with pytest.raises(PermissionError, match="not in the governor's proposal store"):
        gov.apply_approved_proposal(forged)
    assert gov.boundaries.get_boundary("cpu_limit").current_limit == 80
