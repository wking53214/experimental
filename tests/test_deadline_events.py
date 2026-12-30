"""P3-2 deadline contract v1, sections 3 to 6: events are saved before they are confirmed, counted once, and never missed quietly."""
import copy
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from integrations.deadline_events import ENDS, MAX_EVENTS, START, DeadlineIntake, OutOfStep, Refused, StateError
from src.governance.governor import Governor
from src.governance.operators import OperatorRegistry

MS = 1_000_000
OPS = "alice-secret-1"
BID = "stack.agent.a.deadline_ns"


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def governor(tmp_path, advisory=True):
    ops = OperatorRegistry(iterations=1000)
    ops.register("alice", OPS)
    return Governor(store_path=str(tmp_path / "ev"), audit_path=str(tmp_path / "audit.jsonl"), advisory=advisory, operators=ops)


def intake(tmp_path, **kw):
    return DeadlineIntake(kw.pop("gov", None) or governor(tmp_path), str(tmp_path / "events.json"), **kw)


class Kernel:
    """A stand-in for the sender: a run record that grows, and batches cut from it."""

    def __init__(self, kernel_id="k1", origin="supervisor"):
        self.id, self.origin, self.at, self.n = kernel_id, origin, dict(START), 0

    def event(self, position, agent="a", outcome="killed", **kw):
        self.n += 1
        return {"event_id": f"{self.n:032x}", "position": position, "fingerprint": f"{position:064x}", "agent_id": agent,
                "permit": "c" * 64, "approved_ns": 3000 * MS, "governed_ns": 400 * MS, "governed_version": 2, "confirmed": True,
                "applied_ns": 400 * MS, "elapsed_ns": 401 * MS, "outcome": outcome, "origin": self.origin,
                "recorded_at_ms": 1, **kw}

    def row(self, agent="a", last=None, open=0, overdue=0, median=None, **ends):
        last = last or next((e for e in reversed(ENDS) if ends.get(e)), None)
        return {"agent_id": agent, **dict.fromkeys(ENDS, 0), **ends, "open": open, "overdue": overdue, "last_end": last,
                "finished_median_ns": median}

    def batch(self, killed=0, records=None, rows=None, events=None, advance=True, **ends):
        """`killed` kills and any other ends of agent a, over `records` records."""
        start, first = dict(self.at), self.at["position"]
        n = records if records is not None else killed + sum(ends.values())
        if events is None:
            events = [self.event(first + 1 + i) for i in range(killed)]
        if rows is None:
            rows = [self.row(killed=killed, **ends)] if killed or ends else []
        end = {**start, "position": first + n, "fingerprint": f"{first + n:064x}"} if n else dict(start)
        b = {"contract": 1, "kernel_id": self.id, "origin": self.origin, "from": start, "to": end, "events": events, "agents": rows}
        if advance:
            self.at = end
        return b


def state(i, kernel="k1", agent="a"):
    return i.agent_state(kernel, agent)["state"]


class TestOnceAndOnlyOnce:
    def test_a_kill_is_counted_once_however_often_it_is_sent(self, tmp_path):
        i, k = intake(tmp_path), Kernel()
        b = k.batch(killed=1)
        assert i.accept(b)["duplicate"] is False
        for _ in range(3):
            assert i.accept(copy.deepcopy(b)) == {"saved": b["to"], "duplicate": True}
        assert i.kernels["supervisor/k1"]["agents"]["a"]["killed"] == 1 and i.bridge._tasks["a"] == 1

    def test_also_after_a_restart_of_this_side(self, tmp_path):
        g, k = governor(tmp_path), Kernel()
        b1, b2 = k.batch(killed=2), k.batch(killed=1)
        i = intake(tmp_path, gov=g)
        i.accept(b1), i.accept(b2)
        again = intake(tmp_path)                                  # new governor, new intake, same files
        assert again.position("k1") == b2["to"]
        assert again.accept(b1)["duplicate"] and again.accept(b2)["duplicate"]
        assert again.kernels == i.kernels and again.bridge.export_state() == i.bridge.export_state()

    def test_confirmed_means_on_disk(self, tmp_path):
        i, k = intake(tmp_path), Kernel()
        i.accept(k.batch(killed=1))
        assert json.loads((tmp_path / "events.json").read_text())["kernels"]["supervisor/k1"]["at"] == k.at

    def test_a_crash_before_the_save_causes_a_repeat_not_a_loss_and_not_a_second_recommendation(self, tmp_path, monkeypatch):
        g, k = governor(tmp_path), Kernel()
        i, b = intake(tmp_path, gov=g), k.batch(killed=5)
        monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
        with pytest.raises(StateError):
            i.accept(b)                                           # the recommendation was already made; the save failed
        with pytest.raises(StateError):
            i.accept(b)                                           # and nothing more is taken on top of unsaved memory
        assert state(i) == "unknown"
        monkeypatch.undo()
        g2 = governor(tmp_path)
        again = intake(tmp_path, gov=g2)
        assert again.position("k1") == START and again.accept(b)["duplicate"] is False
        assert again.kernels["supervisor/k1"]["agents"]["a"]["killed"] == 5
        assert len(g2.list_pending_review()) == 1

    def test_a_process_killed_at_any_moment_loses_nothing_it_confirmed(self, tmp_path):
        """A real process, SIGKILLed while it takes batches, over and over."""
        code = ("import sys, json; sys.path.insert(0, sys.argv[2]); sys.path.insert(0, sys.argv[2] + '/tests')\n"
                "from pathlib import Path; from test_deadline_events import *\n"
                "i, k = intake(Path(sys.argv[1])), Kernel(); k.at = i.position('k1'); k.n = k.at['position']\n"
                "print('up', flush=True)\n"
                "while True:\n    i.accept(k.batch(killed=1)); print(k.at['position'], flush=True)\n")
        confirmed = 0
        for round_ in range(4):
            p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(Path(__file__).parents[1])],
                                 stdout=subprocess.PIPE, text=True)
            assert p.stdout.readline() == "up\n"
            timer = threading.Timer(0.15 + 0.07 * round_, p.kill)
            timer.start()
            said = [int(x) for x in p.stdout.read().split("\n")[:-1] if x]
            p.wait()
            confirmed = said[-1] if said else confirmed
            i = intake(tmp_path)
            at = i.position("k1")["position"]
            assert confirmed <= at <= confirmed + 1               # at most the one in flight was saved and not yet said
            row = i.kernels.get("supervisor/k1", {"agents": {"a": {"killed": 0}}})["agents"]["a"]
            assert row["killed"] == at == i.bridge._tasks.get("a", 0)
            confirmed = at
        assert confirmed > 4


class TestNothingMissingQuietly:
    def test_a_gap_is_refused_named_and_reads_unknown_until_it_is_filled(self, tmp_path):
        i, k = intake(tmp_path), Kernel()
        i.accept(k.batch(finished=1))
        assert state(i) == "healthy"
        lost, later = k.batch(killed=1), k.batch(finished=1)
        with pytest.raises(OutOfStep) as e:
            i.accept(later)
        assert e.value.expected == lost["from"] and i.agent_state("k1", "a")["why"] == "events are missing"
        i.accept(lost), i.accept(later)
        assert state(i) == "healthy" and i.kernels["supervisor/k1"]["agents"]["a"]["killed"] == 1

    def test_a_record_rewritten_behind_our_back_is_refused(self, tmp_path):
        i, k = intake(tmp_path), Kernel()
        i.accept(k.batch(finished=2))
        forged = k.batch(finished=1, advance=False)
        forged["from"]["fingerprint"] = "f" * 64
        with pytest.raises(OutOfStep):
            i.accept(forged)
        assert i.agent_state("k1", "a")["why"] == "the kernel's record was changed"
        other_history = k.batch(finished=0, advance=False)
        other_history["from"], other_history["to"] = dict(START), {**k.at, "fingerprint": "e" * 64}
        with pytest.raises(OutOfStep):
            i.accept(other_history)

    def test_silence_a_restart_and_a_stranger_all_read_unknown(self, tmp_path):
        clock = Clock()
        i, k = intake(tmp_path, clock=clock, max_age_s=60), Kernel()
        assert state(i) == "unknown"
        i.accept(k.batch(finished=1))
        assert state(i) == "healthy" and state(i, agent="nobody") == "unknown" and state(i, kernel="k2") == "unknown"
        clock.t += 59
        assert state(i) == "healthy"
        clock.t += 2
        assert "no report" in i.agent_state("k1", "a")["why"]
        i.accept(k.batch())                                       # a report that nothing happened is a sign of life
        assert state(i) == "healthy"
        assert state(intake(tmp_path, clock=clock)) == "unknown"

    def test_an_old_batch_sent_again_is_not_a_sign_of_life(self, tmp_path):
        clock = Clock()
        i, k = intake(tmp_path, clock=clock), Kernel()
        b = k.batch(finished=1)
        i.accept(b)
        clock.t += 61
        assert i.accept(b)["duplicate"] and state(i) == "unknown"

    @pytest.mark.parametrize("row, why", [
        (dict(open=1, overdue=1), "past its deadline"), (dict(unconfirmed=1), "may still be running"), (dict(unknown=1), "not known")])
    def test_a_run_whose_end_nobody_knows_is_not_healthy(self, tmp_path, row, why):
        i, k = intake(tmp_path), Kernel()
        events = [k.event(1, outcome="unconfirmed")] if "unconfirmed" in row else []
        i.accept(k.batch(records=1, events=events, rows=[k.row(**row)]))
        assert why in i.agent_state("k1", "a")["why"]
        i.accept(k.batch(finished=1))
        assert state(i) == "healthy"

    def test_moving_to_the_next_record_file_neither_loses_nor_repeats(self, tmp_path):
        i, k = intake(tmp_path), Kernel()
        old = k.batch(killed=2)
        i.accept(old)
        move = k.batch()
        move["to"] = {"segment": 2, "position": 0, "fingerprint": ""}
        i.accept(move)
        k.at = move["to"]
        assert i.accept(old)["duplicate"] and i.accept(move)["duplicate"]
        i.accept(k.batch(killed=1))
        assert i.kernels["supervisor/k1"]["agents"]["a"]["killed"] == 3
        skipped = k.batch()
        skipped["to"] = {"segment": 4, "position": 0, "fingerprint": ""}
        with pytest.raises(Refused):
            i.accept(skipped)


class TestOnlyTheContract:
    def change(self, path, value):
        def f(b):
            for p in path[:-1]:
                b = b[p]
            if value is KeyError:
                del b[path[-1]]
            else:
                b[path[-1]] = value
        return f

    @pytest.mark.parametrize("path, value", [
        (("contract",), 2), (("contract",), "1"), (("contract",), True), (("contract",), KeyError), (("extra",), 1), (("origin",), KeyError),
        (("origin",), "live"), (("origin",), ["supervisor"]), (("kernel_id",), ""), (("kernel_id",), "a\nb"),
        (("events", 0, "origin"), KeyError), (("events", 0, "origin"), "simulated"), (("events", 0, "tokens_deficit"), 5),
        (("events", 0, "outcome"), "token_exhausted"), (("events", 0, "outcome"), "memory_exceeded"), (("events", 0, "agent_id"), "other"),
        (("events", 0, "elapsed_ns"), 399 * MS), (("events", 0, "applied_ns"), 3001 * MS), (("events", 0, "governed_ns"), None),
        (("events", 0, "approved_ns"), -1), (("events", 0, "approved_ns"), 1.5), (("events", 0, "position"), 9), (("events", 0, "confirmed"), 1),
        (("events",), []), (("events",), {}), (("agents",), []), (("agents", 0, "killed"), 2), (("agents", 0, "late"), 1),
        (("agents", 0, "overdue"), 1), (("agents", 0, "last_end"), "finished"), (("agents", 0, "last_end"), None),
        (("to", "position"), 0), (("to", "fingerprint"), ""), (("to", "segment"), 0), (("from",), None)])
    def test_anything_else_is_refused_counted_and_changes_nothing(self, tmp_path, path, value):
        i, k = intake(tmp_path), Kernel()
        b = k.batch(killed=1)
        self.change(path, value)(b)
        with pytest.raises(Refused):
            i.accept(b)
        assert i.refused == 1 and not i.kernels and not (tmp_path / "events.json").exists() and not i.bridge._agents

    def test_every_name_the_kernel_accepts_is_accepted_here(self, tmp_path):
        i = intake(tmp_path)
        for n, name in enumerate(("a b", "\u00a0", "\u200b", "\u0085", "\u4ee3\u7406", '"\\', "x" * 128)):
            k = Kernel(f"k{n}")
            i.accept(k.batch(records=1, events=[k.event(1, agent=name)], rows=[k.row(agent=name, killed=1)]))
            assert state(i, f"k{n}", name) == "healthy"

    def test_junk_that_is_not_even_a_batch(self, tmp_path):
        i = intake(tmp_path)
        for junk in (None, [], "x", 5, {}):
            with pytest.raises(Refused):
                i.accept(junk)
        assert i.refused == 5

    def test_repeated_and_out_of_order_events_inside_one_batch(self, tmp_path):
        i, k = intake(tmp_path), Kernel()
        one, two = k.event(1), k.event(2)
        for events in ([two, one], [one, {**two, "event_id": one["event_id"]}], [one, {**two, "position": 1}]):
            with pytest.raises(Refused):
                i.accept(k.batch(events=events, records=2, rows=[k.row(killed=2)], advance=False))


class TestWhatTheGovernorLearns:
    def test_five_real_kills_make_one_recommendation_and_change_no_limit(self, tmp_path):
        g, k = governor(tmp_path), Kernel()
        i = intake(tmp_path, gov=g)
        i.accept(k.batch(killed=4))
        assert not g.list_pending_review()
        i.accept(k.batch(killed=1))
        (p,) = g.list_pending_review()
        assert p.boundary_id == BID and p.current_value == 3000 * MS and p.proposed_value == pytest.approx(2700 * MS)
        assert g.boundary_status(BID)["limit"] == 3000 * MS
        g.apply_operator_decision(p.proposal_id, "approve", "alice", credential=OPS)
        assert g.boundary_status(BID)["limit"] == pytest.approx(2700 * MS)

    def test_the_longest_kernel_name_still_gets_through(self, tmp_path):
        g = governor(tmp_path)
        intake(tmp_path, gov=g).accept(Kernel("k" * 128).batch(killed=5))
        assert len(g.list_pending_review()) == 1

    def test_late_unconfirmed_cancelled_and_failed_runs_are_not_traps(self, tmp_path):
        g, k = governor(tmp_path), Kernel()
        i = intake(tmp_path, gov=g)
        for _ in range(10):
            p = k.at["position"]
            events = [k.event(p + 1, outcome="late"), k.event(p + 2, outcome="unconfirmed")]
            i.accept(k.batch(records=4, events=events, rows=[k.row(late=1, unconfirmed=1, cancelled=1, failed=1)]))
        assert not g.list_pending_review() and i.bridge._tasks["a"] == 40

    def test_simulated_kills_never_reach_a_real_agents_limit(self, tmp_path):
        g, real, sim = governor(tmp_path), Kernel(), Kernel(origin="simulated")
        i = intake(tmp_path, gov=g)
        i.accept(sim.batch(killed=50))
        i.accept(real.batch(killed=4))
        assert not g.list_pending_review()
        s = i.status()
        assert s["simulated"]["k1"]["agents"]["a"]["killed"] == 50 and s["supervisor"]["k1"]["agents"]["a"]["killed"] == 4

    def test_it_will_not_start_where_events_could_tighten_on_their_own(self, tmp_path):
        with pytest.raises(ValueError, match="advisory"):
            intake(tmp_path, gov=governor(tmp_path, advisory=False))

    def test_limits_the_contract_does_not_cover_are_never_made_tighter(self, tmp_path):
        g = governor(tmp_path)
        intake(tmp_path, gov=g).accept(Kernel().batch(killed=5))
        for other in ("tokens_capacity", "memory_capacity_bytes"):
            assert g.boundary_status(f"stack.agent.a.{other}")["limit"] == 2 ** 53


class TestBounds:
    def test_a_flood_fills_nothing_past_its_size_and_every_drop_is_counted(self, tmp_path):
        i, sizes = intake(tmp_path, max_agents=20, max_kernels=2), []
        k = Kernel()
        for r in range(40):
            rows, events, p = [], [], k.at["position"]
            for n in range(25):
                events.append(k.event(p + n + 1, agent=f"agent-{r % 20}-{n}"))
                rows.append(k.row(agent=f"agent-{r % 20}-{n}", killed=1))
            i.accept(k.batch(records=25, events=events, rows=rows))
            sizes.append((tmp_path / "events.json").stat().st_size)
        kept = i.kernels["supervisor/k1"]
        assert len(kept["agents"]) == 20 and kept["untracked"] == 40 * 25 - sum(a["killed"] for a in kept["agents"].values())
        assert len(i.bridge._agents) <= 20 and state(i, agent="agent-19-24") == "unknown"
        assert sizes[-1] < 2 * sizes[19]
        i.accept(Kernel("k2").batch(finished=1))
        with pytest.raises(Refused):
            i.accept(Kernel("k3").batch(finished=1))

    def test_a_batch_has_a_size(self, tmp_path):
        with pytest.raises(Refused):
            intake(tmp_path).accept(Kernel().batch(killed=MAX_EVENTS + 1))


class TestSavedState:
    def test_a_damaged_file_or_one_without_its_audit_log_stops_the_start(self, tmp_path):
        i = intake(tmp_path)
        i.accept(Kernel().batch(killed=1))
        (tmp_path / "audit.jsonl").unlink()
        with pytest.raises(StateError, match="audit log"):
            intake(tmp_path)
        for junk in ("{", "[]", '{"version": 9}', '{"version": 1}'):
            (tmp_path / "events.json").write_text(junk)
            with pytest.raises(StateError):
                intake(tmp_path)


@pytest.fixture
def server(tmp_path):
    import socket
    import urllib.error
    import urllib.request
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "ADJUDICATION_SOURCE_TOKENS": "reporter=rep-token-1", "ADJUDICATION_OPERATOR_TOKENS": "alice=ops-token-1",
           "ADJUDICATION_AUDIT_LOG": str(tmp_path / "audit.jsonl"), "ADJUDICATION_ADVISORY": "1",
           "ADJUDICATION_DEADLINE_STATE": str(tmp_path / "events.json")}
    root = Path(__file__).parents[1]
    p = subprocess.Popen([sys.executable, "scripts/adjudication_server.py", str(port)], cwd=root, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def call(path, body=None, token="rep-token-1"):
        r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", None if body is None else json.dumps(body).encode(),
                                   {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=5) as x:
                return x.status, json.loads(x.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    for _ in range(100):
        try:
            call("/health")
            break
        except OSError:
            time.sleep(0.05)
    yield call
    p.kill()
    p.wait()


class TestOverHttp:
    def test_the_whole_exchange(self, server):
        k = Kernel()
        assert server("/deadline-events?kernel_id=k1") == (200, START)
        b1, b2 = k.batch(killed=1), k.batch(killed=1)
        code, r = server("/deadline-events", b2)
        assert code == 409 and r["expected"] == START
        assert server("/deadline-events", b1) == (200, {"saved": b1["to"], "duplicate": False})
        assert server("/deadline-events", b1)[1]["duplicate"] is True
        assert server("/deadline-events", {**b2, "contract": 2})[0] == 400
        s = server("/deadline-status")[1]
        assert s["supervisor"]["k1"]["agents"]["a"]["state"] == "healthy" and s["refused"] == 2

    def test_only_a_reporter_may_send_and_it_may_do_nothing_more(self, server):
        b = Kernel().batch(killed=1)
        assert server("/deadline-events", b, token="wrong")[0] == 401
        assert server("/deadline-events", b, token="ops-token-1")[0] == 403
        assert server("/boundaries", {"boundary_id": "x", "initial_limit": 1})[0] == 403


def test_the_server_refuses_a_setup_in_which_events_could_tighten(tmp_path):
    root = Path(__file__).parents[1]
    for env in ({"ADJUDICATION_AUDIT_LOG": str(tmp_path / "a.jsonl")}, {"ADJUDICATION_ADVISORY": "1"}):
        r = subprocess.run([sys.executable, "scripts/adjudication_server.py", "0"], cwd=root, capture_output=True, text=True, timeout=30,
                           env={**os.environ, "ADJUDICATION_DEADLINE_STATE": str(tmp_path / "e.json"), **env})
        assert r.returncode != 0 and "ADJUDICATION_DEADLINE_STATE needs" in r.stderr
