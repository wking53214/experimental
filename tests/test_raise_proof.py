"""P3-2 deadline contract v1, rule 4: the reply the kernel reads must say who approved the last raise, and never invent one."""
import json

import pytest

from src.governance.governor import Governor
from src.governance.operators import OperatorRegistry

MON, OPS, BID = "monitor-secret-1", "alice-secret-1", "stack.agent.a.deadline_ns"


def boot(tmp_path, verified=True):
    ops = OperatorRegistry(iterations=1000)
    ops.register("alice", OPS)
    who = {"operators": ops} if verified else {"unverified_operators": True}
    g = Governor(store_path=str(tmp_path / "ev"), audit_path=str(tmp_path / "audit.jsonl"), **who)
    g.ensure_boundary(BID, "agent_limit", 1000)
    return g


def tighten(g, to):
    assert g.propose_tightening(BID, source="m", new_limit=to)["status"] == "applied"


def ask(g, to):
    return g.request_loosening(BID, requested_by="m", new_limit=to)["proposal_id"]


def raise_to(g, to):
    g.apply_operator_decision(ask(g, to), "approve_loosen", "alice", credential=OPS)


def test_a_limit_that_only_went_down_has_no_raise(tmp_path):
    g = boot(tmp_path)
    assert g.boundary_status(BID)["last_raise"] is None
    tighten(g, 800)
    assert g.boundary_status(BID)["last_raise"] is None


def test_asking_for_a_raise_or_being_refused_one_is_not_a_raise(tmp_path):
    g = boot(tmp_path)
    tighten(g, 800)
    pid = ask(g, 900)
    assert g.boundary_status(BID)["last_raise"] is None
    with pytest.raises(PermissionError):
        g.apply_operator_decision(pid, "approve_loosen", "alice", credential="wrong")
    s = g.boundary_status(BID)
    assert s["last_raise"] is None and s["limit"] == 800


def test_an_approved_raise_names_the_person_the_version_and_the_value(tmp_path):
    g = boot(tmp_path)
    tighten(g, 800)
    raise_to(g, 900)
    s = g.boundary_status(BID)
    r = s["last_raise"]
    assert (r["version"], r["limit"], r["approved_by"], r["approver_verified"]) == (3, 900, "alice", True)
    assert s["version"] == 3 and r["approval_id"] == g.boundaries.authorized_loosenings[(BID, 3)]
    json.dumps(s)                                                    # it crosses the wire


def test_a_later_tightening_keeps_the_raise_so_a_kernel_that_missed_it_can_still_follow(tmp_path):
    g = boot(tmp_path)
    tighten(g, 500)
    raise_to(g, 900)
    tighten(g, 810)
    s = g.boundary_status(BID)
    assert (s["limit"], s["version"]) == (810, 4) and (s["last_raise"]["version"], s["last_raise"]["limit"]) == (3, 900)


def test_the_newest_of_two_raises_is_the_one_reported(tmp_path):
    g = boot(tmp_path)
    tighten(g, 500)
    raise_to(g, 600)
    raise_to(g, 700)
    assert g.boundary_status(BID)["last_raise"]["limit"] == 700


def test_the_approval_survives_a_restart(tmp_path):
    g = boot(tmp_path)
    tighten(g, 800)
    raise_to(g, 900)
    before = g.boundary_status(BID)["last_raise"]
    assert before and boot(tmp_path).boundary_status(BID)["last_raise"] == before


def test_a_name_nobody_checked_is_reported_as_unverified(tmp_path):
    g = boot(tmp_path, verified=False)
    tighten(g, 800)
    g.apply_operator_decision(ask(g, 900), "approve_loosen", "anyone")
    r = g.boundary_status(BID)["last_raise"]
    assert r["approved_by"] == "anyone" and r["approver_verified"] is False
