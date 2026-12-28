"""Advisory mode: automation recommends, a named operator decides, and nothing else about the ratchet changes."""
import csv
import json
import random
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer

import pytest

import scripts.adjudication_server as srv
from integrations.stack_traps import TrapBridge, TrapPolicy
from scripts import advisory_report
from src.governance.audit_log import AuditIntegrityError
from src.governance.governor import Governor
from src.governance.operators import OperatorRegistry
from src.governance.proposal import AdaptationDirection
from src.governance.rollback import RollbackReason

ALICE = "alice-secret-1"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def gov(tmp_path, durable=False, **kw):
    ops = OperatorRegistry(iterations=1000)
    ops.register("alice", ALICE)
    if durable:
        kw["audit_path"] = str(tmp_path / "audit.jsonl")
    kw.setdefault("advisory", True)
    return Governor(store_path=str(tmp_path / "ev"), operators=ops, **kw)


def limit(g, b="b"):
    return g.boundaries.get_boundary(b).current_limit


def tighten(g, b="b", **kw):
    kw.setdefault("factor", 0.9)
    return g.propose_tightening(b, source="mon", **kw)


def decide(g, r, decision="approve", why=""):
    return g.apply_operator_decision(r["proposal_id"], decision, "alice", why, credential=ALICE)


@pytest.fixture
def g(tmp_path):
    g = gov(tmp_path)
    g.boundaries.create_boundary("b", "rate", 100.0)
    return g


class TestNothingAppliesWithoutAPerson:
    def test_a_signal_only_recommends(self, g):
        r = tighten(g, evidence={"x": 1})
        assert r["status"] == "recommended" and r["recommended_limit"] == 90.0 and r["limit_after"] == 100.0
        assert limit(g) == 100.0
        assert [p.proposal_id for p in g.list_pending_review()] == [r["proposal_id"]]

    def test_an_operator_approval_applies_it_and_does_not_spend_the_breaker(self, g):
        for expected in (90.0, 81.0, 72.9, 65.61, 59.049):      # five steps: past the automatic cap of three
            decide(g, tighten(g))
            assert limit(g) == pytest.approx(expected)
        assert g.boundary_status("b")["automatic_tightenings_since_acknowledgement"] == 0
        assert g.verify_governance_integrity()[0]

    def test_the_built_in_detector_path_only_recommends(self, g):
        for _ in range(10):
            g.execute_against_boundary("b", 500.0)
            p = g.detect_and_propose_adaptation("b")
            if p is not None:
                p, _ = g.authorize_proposal(p)
                with pytest.raises(ValueError, match="not approved"):
                    g.apply_approved_proposal(p)
        assert limit(g) == 100.0
        assert len(g.audit.find("recommendation")) == 1 and len(g.list_pending_review()) == 1

    def test_hostile_signals_never_move_a_limit(self, g):
        rnd = random.Random(1)
        for i in range(400):
            kw = rnd.choice([{"factor": rnd.uniform(1e-9, 0.999)}, {"new_limit": rnd.choice([1e308, -1e9, 0.0, 99.9, 100.0, 101.0])}])
            tighten(g, idempotency_key=rnd.choice([None, f"k{rnd.randrange(20)}"]), **{"factor": None, **kw})
            if rnd.random() < 0.3:
                for p in g.list_pending_review():
                    g.apply_operator_decision(p.proposal_id, "reject", "alice", credential=ALICE)
            assert limit(g) == 100.0
        assert g.verify_governance_integrity()[0]

    def test_a_wrong_credential_decides_nothing(self, g):
        r = tighten(g)
        with pytest.raises(PermissionError):
            g.apply_operator_decision(r["proposal_id"], "approve", "alice", credential="wrong-secret")
        assert limit(g) == 100.0 and len(g.list_pending_review()) == 1

    def test_loosening_still_needs_a_person_and_the_floor_still_holds(self, g):
        assert g.request_loosening("b", requested_by="mon", new_limit=200)["status"] == "pending_review"
        r = tighten(g, factor=0.01)
        assert r["recommended_limit"] == 20.0 and r["clamped_to_floor"]
        decide(g, r)
        assert limit(g) == 20.0 and tighten(g)["status"] == "at_floor"

    def test_automatic_mode_is_unchanged(self, tmp_path):
        g = gov(tmp_path, advisory=False)
        g.boundaries.create_boundary("b", "rate", 100.0)
        assert tighten(g)["status"] == "applied" and limit(g) == 90.0
        assert g.boundary_status("b")["mode"] == "automatic"


class TestTheQueueStaysReadable:
    def test_one_open_recommendation_per_boundary(self, g):
        first = tighten(g)
        for _ in range(50):
            again = tighten(g)
            assert again["status"] == "recommendation_open" and again["proposal_id"] == first["proposal_id"]
        assert len(g.list_pending_review()) == 1 and len(g.audit.find("recommendation")) == 1

    def test_a_retry_with_the_same_key_is_the_same_recommendation(self, g):
        a, b = tighten(g, idempotency_key="e1"), tighten(g, idempotency_key="e1")
        assert b["duplicate"] and b["proposal_id"] == a["proposal_id"]

    def test_a_rejection_mutes_that_boundary_only_and_only_for_a_while(self, tmp_path):
        clock = Clock()
        g = gov(tmp_path, clock=clock, advisory_mute_s=3600)
        for b in ("b", "c"):
            g.boundaries.create_boundary(b, "rate", 100.0)
        decide(g, tighten(g), "reject", "normal batch day")
        assert tighten(g)["status"] == "muted" and limit(g) == 100.0
        assert tighten(g, "c")["status"] == "recommended"
        clock.t += 3601
        assert tighten(g)["status"] == "recommended"

    @pytest.mark.parametrize("bad", [-1, float("nan"), True])
    def test_a_bad_mute_time_is_refused(self, tmp_path, bad):
        with pytest.raises(ValueError):
            gov(tmp_path, advisory_mute_s=bad)


class TestStaleRecommendations:
    def test_approving_after_the_limit_changed_applies_nothing(self, g):
        r = tighten(g)                                                       # 100 -> 90
        up = g.request_loosening("b", requested_by="mon", new_limit=200)
        decide(g, up, "approve_loosen")
        with pytest.raises(ValueError, match="withdrawn"):
            decide(g, r)
        assert limit(g) == 200 and not g.list_pending_review()
        assert len(g.audit.find("recommendation_withdrawn")) == 1
        assert tighten(g)["recommended_limit"] == 180.0                      # withdrawing is not a rejection: no mute

    def test_an_approved_tightening_can_never_raise_a_limit(self, g):
        """Not a queued recommendation, so the stale check does not see it: the direction check must."""
        p = g.proposals.create_proposal("b", [], 100.0, 90.0, "old", AdaptationDirection.TIGHTEN)
        g.boundaries.update_boundary("b", 50.0)
        with pytest.raises(ValueError, match="raise the limit"):
            g.apply_operator_decision(p.proposal_id, "approve", "alice", credential=ALICE)
        assert limit(g) == 50.0
        assert not [d for d in g.authority.decisions if d.decided_by == "alice"]


class TestRollback:
    def tighter_before(self, g):
        up = g.request_loosening("b", requested_by="mon", new_limit=200)
        decide(g, up, "approve_loosen")                                      # rolling back 200 -> 100 is a tightening
        return up["proposal_id"]

    def test_a_system_rollback_that_tightens_is_queued(self, g):
        assert g.rollback.execute_rollback(self.tighter_before(g), "b", RollbackReason.DEGRADED_METRICS) is None
        assert limit(g) == 200 and len(g.list_pending_review()) == 1

    def test_an_operator_rollback_is_that_operators_decision(self, g):
        d = g.rollback.execute_rollback(self.tighter_before(g), "b", RollbackReason.DEGRADED_METRICS,
                                        operator_id="alice", credential=ALICE)
        assert d is not None and limit(g) == 100.0 and not g.list_pending_review()


class TestRestart:
    def test_open_decided_and_muted_all_survive(self, tmp_path):
        g = gov(tmp_path, durable=True)
        for b in ("open", "yes", "no"):
            g.boundaries.create_boundary(b, "rate", 100.0)
        r = {b: tighten(g, b, evidence={"b": b}, idempotency_key=f"k-{b}") for b in ("open", "yes", "no")}
        decide(g, r["yes"]); decide(g, r["no"], "reject")
        g2 = gov(tmp_path, durable=True)
        pending = g2.list_pending_review()
        assert [p.proposal_id for p in pending] == [r["open"]["proposal_id"]]
        assert pending[0].notes == {"source": "mon", "evidence": {"b": "open"}}
        assert limit(g2, "yes") == 90.0 and g2.proposals.get_proposal(r["yes"]["proposal_id"]).status.value == "applied"
        assert tighten(g2, "no")["status"] == "muted"
        assert tighten(g2, "open", idempotency_key="k-open")["duplicate"]
        decide(g2, r["open"])                                                # the same id still decides it
        assert limit(g2, "open") == 90.0 and g2.verify_governance_integrity()[0]
        g3 = gov(tmp_path, durable=True)
        assert not g3.list_pending_review() and limit(g3, "open") == 90.0

    def test_a_log_written_with_the_old_field_name_still_stops_a_retry(self, tmp_path):
        from src.governance import audit_log
        g = gov(tmp_path, durable=True)
        g.boundaries.create_boundary("b", "rate", 100.0)
        tighten(g, idempotency_key="k1")
        log, prev, out = tmp_path / "audit.jsonl", audit_log.GENESIS, []
        for e in map(json.loads, log.read_text().splitlines()):              # the same history, as it used to be written
            if "event_id" in e["payload"]:
                e["payload"]["signal_key"] = e["payload"].pop("event_id")
            e["prev"] = prev
            e["hash"] = prev = audit_log._entry_hash(prev, e["seq"], e["ts"], e["kind"], e["payload"])
            out.append(json.dumps(e))
        log.write_text("\n".join(out) + "\n")
        assert "signal_key" in log.read_text()
        assert tighten(gov(tmp_path, durable=True), idempotency_key="k1")["duplicate"]

    def test_a_withdrawn_recommendation_does_not_come_back(self, tmp_path):
        g = gov(tmp_path, durable=True)
        g.boundaries.create_boundary("b", "rate", 100.0)
        tighten(g)
        decide(g, g.request_loosening("b", requested_by="mon", new_limit=200), "approve_loosen")
        assert tighten(g)["status"] == "recommended"                         # withdraws the first, files a new one
        assert [p.proposed_value for p in gov(tmp_path, durable=True).list_pending_review()] == [180.0]

    def test_a_recommendation_that_cannot_be_logged_is_not_made(self, g, monkeypatch):
        real = g.audit.append
        monkeypatch.setattr(g.audit, "append", lambda k, p: (_ for _ in ()).throw(AuditIntegrityError("disk"))
                            if k == "recommendation" else real(k, p))
        with pytest.raises(AuditIntegrityError):
            tighten(g)
        assert not g.list_pending_review() and g.recommendation_block("b") is None


class TestTrapBridge:
    DEFAULTS = {"deadline_ns": 100_000_000, "tokens_capacity": 4000, "memory_capacity_bytes": 512 << 20}

    def bridge(self, tmp_path, **policy):
        g = gov(tmp_path)
        return g, TrapBridge(g, defaults=self.DEFAULTS, policy=TrapPolicy(**policy))

    def slice(self, b, n, traps, **kw):
        b.observe_transactions("a1", n, **kw)
        self.k = getattr(self, "k", 0)
        out = []
        for _ in range(traps):
            self.k += 1
            out += b.ingest([{"trap_id": f"t{self.k}", "agent_id": "a1", "trap_reason": "deadline_exceeded",
                              "trap_outcome": "HALT"}])
        return out

    def test_the_kernel_keeps_the_old_limit_until_a_person_approves(self, tmp_path):
        g, b = self.bridge(tmp_path)
        r = self.slice(b, 100, 5)[0]
        assert r["status"] == "recommended" and b.limit_for("a1", "deadline_exceeded") == 100_000_000
        decide(g, r)
        assert b.limit_for("a1", "deadline_exceeded") == 90_000_000

    def test_an_approved_tightening_still_gets_its_canary_review(self, tmp_path):
        g, b = self.bridge(tmp_path, validate_after=2, min_canary_tasks=10)
        r = self.slice(b, 100, 5)[0]
        for _ in range(4):
            self.slice(b, 100, 0, canary_tasks=10)
        assert not b.verdicts                                                # nothing is tightened, nothing to judge
        decide(g, r)
        for _ in range(4):
            self.slice(b, 100, 30, canary_tasks=20)                          # harm only on the tightened group
        assert b.verdicts and b.verdicts[-1]["verdict"] == "DEGRADED"
        assert b.counts["recommendation_applied"] == 1
        assert [p.direction.value for p in g.list_pending_review()].count("loosen") == 1

    def test_an_agent_with_an_open_recommendation_is_not_evicted(self, tmp_path):
        g = gov(tmp_path)
        b = TrapBridge(g, defaults=self.DEFAULTS, max_agents=2)
        self.slice(b, 100, 5)
        for i in range(10):
            b.ingest([{"trap_id": f"z{i}", "agent_id": f"z{i}", "trap_reason": "deadline_exceeded", "trap_outcome": "HALT"}])
        assert "a1" in b._agents


class TestReport:
    def test_it_reads_the_decisions_and_never_touches_the_log(self, tmp_path, capsys):
        g = gov(tmp_path, durable=True)
        for b in ("yes", "no", "open"):
            g.boundaries.create_boundary(b, "rate", 100.0)
        decide(g, tighten(g, "yes", reason="=cmd()"), why="clear runaway")
        decide(g, tighten(g, "no"), "reject", "=HYPERLINK(1)")
        tighten(g, "open", evidence={"traps": 7})
        log = tmp_path / "audit.jsonl"
        with open(log, "a") as f:
            f.write('{"seq": 99, "half')                                     # the governor is mid-write
        before = log.read_bytes()
        assert advisory_report.main([str(log), "--csv", str(tmp_path / "o.csv")]) == 0
        assert log.read_bytes() == before
        s = json.loads(capsys.readouterr().out)
        assert (s["approved"], s["rejected"], s["waiting"], s["approved_share_of_decided"]) == (1, 1, 1, 0.5)
        got = {r["boundary_id"]: r for r in csv.DictReader(open(tmp_path / "o.csv"))}
        assert got["yes"]["operator"] == "alice" and got["yes"]["rationale"] == "clear runaway"
        assert got["no"]["rationale"] == "'=HYPERLINK(1)" and json.loads(got["open"]["evidence"]) == {"traps": 7}

    def test_a_tampered_log_is_refused(self, tmp_path, capsys):
        g = gov(tmp_path, durable=True)
        g.boundaries.create_boundary("b", "rate", 100.0)
        decide(g, tighten(g), "reject")
        log = tmp_path / "audit.jsonl"
        log.write_text(log.read_text().replace('"rejected"', '"operator_approved"'))
        assert advisory_report.main([str(log)]) == 1 and "REFUSING" in capsys.readouterr().err


class TestOverHttp:
    def test_a_source_recommends_and_an_operator_decides(self, tmp_path, monkeypatch):
        g = Governor(store_path=str(tmp_path / "ev"), advisory=True)
        g.boundaries.create_boundary("b", "rate", 100.0)
        monkeypatch.setattr(srv, "GOV", g)
        monkeypatch.setattr(srv, "OPERATOR_TOKENS", {"alice-token-1": "alice"})
        monkeypatch.setattr(srv, "SOURCE_TOKENS", {"mon-token-1": "mon"})
        httpd = HTTPServer(("127.0.0.1", 0), srv.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def call(tok, method, path, body=None):
            req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}{path}", method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {tok}"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            code, r = call("mon-token-1", "POST", "/signals/tighten", {"boundary_id": "b", "factor": 0.9, "evidence": {"z": 5}})
            assert code == 200 and r["status"] == "recommended"
            assert call("mon-token-1", "GET", "/boundaries/b")[1]["limit"] == 100.0
            path = f"/proposals/{r['proposal_id']}/decide"
            assert call("mon-token-1", "POST", path, {"decision": "approve"})[0] == 403
            p = call("alice-token-1", "GET", "/proposals/pending")[1]["proposals"][0]
            assert p["evidence"] == {"z": 5} and p["source"] == "mon" and p["direction"] == "tighten"
            assert call("alice-token-1", "POST", path, {"decision": "approve"})[1]["status"] == "applied"
            assert call("mon-token-1", "GET", "/boundaries/b")[1]["limit"] == 90.0
        finally:
            httpd.shutdown()
