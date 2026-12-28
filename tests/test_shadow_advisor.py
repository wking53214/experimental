"""Claude Code timings -> recommendations (tools/shadow): the recorder, its installer, and the advisor."""
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "shadow"))
import advise
import install
import shadow_report
import transcript_calls
from integrations.stack_traps import TrapBridge, TrapPolicy
from src.governance.governor import Governor

HOOK = ROOT / "tools" / "shadow" / "shadow_hook.py"


def hook(tmp, **payload):
    env = {**os.environ, "STACK_SHADOW_LOG": str(tmp / "calls.jsonl")}
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), text=True, capture_output=True, env=env)
    assert r.returncode == 0 and not r.stdout and not r.stderr
    f = tmp / "calls.jsonl"
    return json.loads(f.read_text().splitlines()[-1]) if f.exists() else None


class TestRecorder:
    def test_it_keeps_claude_codes_own_duration(self, tmp_path):
        r = hook(tmp_path, hook_event_name="PostToolUse", tool_use_id="t", tool_name="Bash", duration_ms=3028)
        assert (r["t"], r["ok"], r["dur_ms"]) == ("end", True, 3028)

    def test_a_failed_call_is_an_ending_and_its_error_text_is_not_kept(self, tmp_path):
        hook(tmp_path, hook_event_name="PostToolUseFailure", tool_use_id="t", tool_name="Bash", duration_ms=120000,
             error="secret-path/x failed", is_interrupt=False)
        text = (tmp_path / "calls.jsonl").read_text()
        assert json.loads(text)["ok"] is False and json.loads(text)["dur_ms"] == 120000 and "secret" not in text

    @pytest.mark.parametrize("bad", [None, "12", True])
    def test_a_missing_or_odd_duration_is_null(self, tmp_path, bad):
        assert hook(tmp_path, hook_event_name="PostToolUse", tool_use_id="t", tool_name="X", duration_ms=bad)["dur_ms"] is None

    def test_the_pid_is_not_the_throwaway_shell(self, tmp_path):
        env = {**os.environ, "STACK_SHADOW_LOG": str(tmp_path / "c.jsonl")}
        subprocess.run(["sh", "-c", f"{sys.executable} {HOOK} || true"], env=env, text=True,
                       input=json.dumps({"hook_event_name": "PreToolUse", "tool_use_id": "t", "tool_name": "Bash"}))
        assert json.loads((tmp_path / "c.jsonl").read_text())["ppid"] == os.getpid()

    def test_the_weekly_report_does_not_count_time_at_a_permission_prompt(self, tmp_path):
        c = tmp_path / "c.jsonl"
        c.write_text('{"t":"start","id":"a","ts":0,"tool":"Bash","ppid":1}\n{"t":"end","id":"a","ts":600,"tool":"Bash","dur_ms":2000}\n')
        got, = shadow_report.build(60, str(c), str(tmp_path / "none"))
        assert got["dur"] == 2.0 and not got["long"]


class TestInstaller:
    def run(self, tmp_path, *args):
        return install.main([*args, "--settings", str(tmp_path / "settings.json")])

    def read(self, tmp_path):
        return json.loads((tmp_path / "settings.json").read_text())

    def test_it_covers_failures_and_runs_in_the_background(self, tmp_path):
        assert self.run(tmp_path) == 0
        h = self.read(tmp_path)["hooks"]
        assert set(h) == {"PreToolUse", "PostToolUse", "PostToolUseFailure"}
        assert all(g["hooks"][0]["async"] is True and g["matcher"] == "*" for v in h.values() for g in v)

    def test_a_missing_hook_file_cannot_block_a_tool(self, tmp_path, monkeypatch):
        """Exit status 2 is what python3 gives for a missing script AND what tells Claude Code to block the call."""
        monkeypatch.setattr(install, "HOOK", tmp_path / "gone dir" / "shadow_hook.py")
        self.run(tmp_path)
        cmd = self.read(tmp_path)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        assert subprocess.run(["python3", str(tmp_path / "gone.py")], capture_output=True).returncode == 2
        r = subprocess.run(["sh", "-c", cmd], capture_output=True)
        assert r.returncode == 0 and not r.stdout and not r.stderr

    def test_other_settings_and_hooks_survive_install_reinstall_and_remove(self, tmp_path):
        mine = {"model": "x", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine.sh"}]}],
                                        "Stop": [{"hooks": [{"type": "command", "command": "stop.sh"}]}]}}
        (tmp_path / "settings.json").write_text(json.dumps(mine))
        self.run(tmp_path); once = self.read(tmp_path); self.run(tmp_path)
        assert self.read(tmp_path) == once and len(once["hooks"]["PreToolUse"]) == 2
        assert once["hooks"]["Stop"] == mine["hooks"]["Stop"]
        self.run(tmp_path, "--remove")
        assert self.read(tmp_path) == mine
        assert (tmp_path / "settings.json.before-shadow").exists()

    @pytest.mark.parametrize("bad", ["{not json", "[]", '{"hooks": []}', '{"hooks": {"Stop": 3}}'])
    def test_settings_it_cannot_read_are_left_alone(self, tmp_path, bad):
        (tmp_path / "settings.json").write_text(bad)
        assert self.run(tmp_path) == 1 and (tmp_path / "settings.json").read_text() == bad


class TestBridgeState:
    def test_stopping_and_starting_changes_no_decision(self, tmp_path):
        """The same random stream through one long-lived bridge and through one rebuilt from JSON after every slice."""
        d = {"deadline_ns": 100.0, "tokens_capacity": 1, "memory_capacity_bytes": 1}
        pol = lambda: TrapPolicy(min_rate=0.01, drift_factor=1.5, drift_recent_reports=1, drift_excess=True, validate_after=3,
                                 min_canary_tasks=5)
        for seed in range(6):
            rnd, k = random.Random(seed), 0
            ga, gb = (Governor(store_path=str(tmp_path / f"{x}{seed}"), max_auto_tightenings=6) for x in "ab")
            a, b = TrapBridge(ga, defaults=d, policy=pol()), TrapBridge(gb, defaults=d, policy=pol())
            told = 0
            for r in range(60):
                for agent in ("x", "y"):
                    med = 20 * (3 if agent == "y" and 20 < r < 40 else 1) * rnd.uniform(.9, 1.1)
                    traps = [{"trap_id": f"{k + i}", "agent_id": agent, "trap_reason": "deadline_exceeded", "trap_outcome": "HALT"}
                             for i in range(rnd.choice([0, 0, 1, 4, 9]))]
                    k += len(traps)
                    out = []
                    for br in (a, b):
                        br.observe_transactions(agent, 50, med, [med * m for m in (1, 1.3, 1.6, 1.8, 2)], 5, min(len(traps), 1))
                        out.append([(x["status"], x["limit_after"]) for x in br.ingest(traps)])
                    assert out[0] == out[1], (seed, r)
                    told += len(out[0])
                state = json.loads(json.dumps(b.export_state()))
                b = TrapBridge(gb, defaults=d, policy=pol())
                b.import_state(state)
            assert told and a.counts == b.counts

    def test_it_refuses_a_used_bridge_and_an_unknown_version(self, tmp_path):
        d = {"deadline_ns": 100.0, "tokens_capacity": 1, "memory_capacity_bytes": 1}
        b = TrapBridge(Governor(store_path=str(tmp_path)), defaults=d)
        with pytest.raises(ValueError):
            b.import_state({"version": 9})
        s = b.export_state()
        b.observe_transactions("x", 5)
        with pytest.raises(ValueError):
            b.import_state(s)


class Log:
    """Writes what the hook writes."""

    def __init__(self, home):
        self.path, self.n = Path(home) / "calls.jsonl", 0

    def add(self, tool, seconds, end=True, **kw):
        self.n += 1
        with open(self.path, "a") as f:
            f.write(json.dumps({"t": "start", "id": f"c{self.n}", "ts": 1e9 + self.n, "tool": tool}) + "\n")
            if end:
                f.write(json.dumps({"t": "end", "id": f"c{self.n}", "ts": 1e9 + self.n, "tool": tool,
                                    "dur_ms": seconds * 1000, "ok": True, **kw}) + "\n")

    def slices(self, tool, n, over=0, normal=2.0, long=300.0):
        for _ in range(n):
            for i in range(advise.SLICE):
                self.add(tool, long if i < over else normal)


@pytest.fixture
def home(tmp_path):
    (tmp_path / "h").mkdir()
    return tmp_path / "h"


def adv(home, **kw):
    a = advise.Advisor(home, **kw)
    return a


def close(a):
    a.close()


class TestAdvisor:
    def test_quick_calls_ask_nothing(self, home):
        Log(home).slices("Read", 20, normal=0.1)
        a = adv(home)
        assert a.update() == 0 and not a.waiting()

    def test_long_calls_become_one_plain_question_and_change_nothing(self, home):
        log = Log(home); log.slices("Bash", 8, over=2); log.slices("Read", 8, normal=0.1)
        a = adv(home); a.update()
        p, = a.waiting()
        d = p.notes["evidence"]["detail"]
        assert d["tool"] == "Bash" and d["longest"][0][1] == 300.0 and d["over_limit"] >= 5
        assert "Bash" in advise.plain(p) and "60 s to 54 s" in advise.plain(p)
        assert a.limit_s("Bash") == 60.0

    def test_an_answer_is_kept_and_not_asked_again(self, home):
        log = Log(home); log.slices("Bash", 8, over=2)
        a = adv(home); a.update(); a.decide(a.waiting()[0], stuck=True, why="hung"); close(a)
        b = adv(home); b.update()
        assert not b.waiting() and b.limit_s("Bash") == 54.0

    def test_a_no_is_quiet_for_a_day_then_asks_again_on_new_evidence(self, home):
        now = [1e9]
        log = Log(home); log.slices("Bash", 4, over=3)
        a = adv(home, clock=lambda: now[0]); a.update(); a.decide(a.waiting()[0], stuck=False)
        log.slices("Bash", 4, over=3); a.update()
        assert not a.waiting() and a.limit_s("Bash") == 60.0
        now[0] += 90000
        log.slices("Bash", 4, over=3); a.update()
        assert len(a.waiting()) == 1 and a.refusals_in_a_row(a.boundary("Bash")) == 1

    def test_running_it_often_gives_the_same_questions_as_running_it_once(self, tmp_path):
        got = []
        for style in ("once", "often"):
            h = tmp_path / style; h.mkdir(); log = Log(h); rnd = random.Random(4)
            for i in range(700):
                log.add(rnd.choice(["Bash", "Grep"]), 200 if rnd.random() < .04 else rnd.uniform(.5, 9))
                if style == "often" and i % 37 == 0:
                    a = adv(h); a.update(); close(a)
            a = adv(h); a.update(); close(a)
            got.append([(p.boundary_id, p.proposed_value, p.notes["evidence"]) for p in a.waiting()])
        assert got[0] == got[1] and got[0]

    def test_a_crash_before_the_state_is_saved_does_not_ask_twice(self, home, monkeypatch):
        Log(home).slices("Bash", 8, over=2)
        a = adv(home)
        monkeypatch.setattr(a, "save", lambda: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            a.update()
        close(a)
        b = adv(home); b.update()
        assert len(b.waiting()) == 1 and len(b.gov.audit.find("recommendation")) == 1

    def test_calls_that_wait_for_a_person_or_never_end_or_have_no_timing_are_not_judged(self, home):
        log = Log(home); log.slices("AskUserQuestion", 8, over=20)
        for _ in range(200):
            log.add("Bash", 500, end=False)
            log.add("Edit", 500, dur_ms=None)
        a = adv(home); a.update()
        assert not a.waiting() and a.state["untimed"] == 200 and a.state["started"] - a.state["ended"] == 200
        assert "no ending recorded" in advise.summary(a) and "200 were recorded by an older hook" in advise.summary(a)

    def test_a_subagent_gets_fifteen_minutes(self, home):
        Log(home).slices("Agent", 8, over=5, long=600)
        a = adv(home); a.update()
        assert not a.waiting()

    def test_half_a_line_and_junk_do_no_harm(self, home):
        log = Log(home); log.slices("Bash", 8, over=2)
        with open(log.path, "a") as f:
            f.write('junk\n{"t":"end"}\n[]\n{"t":"end","id":"zz","ts":1,"tool":"Ba')
        a = adv(home); a.update(); n = a.state["ended"]
        with open(log.path, "a") as f:
            f.write('sh","dur_ms":5}\n')
        a.update()
        assert a.state["ended"] == n + 1 and len(a.waiting()) == 1

    def test_only_you_can_raise_a_limit_and_an_older_question_is_dropped(self, home):
        Log(home).slices("Bash", 8, over=2)
        a = adv(home); a.update(); assert a.waiting()
        a.raise_limit("Bash", 300)
        assert a.limit_s("Bash") == 300.0 and not a.waiting()
        with pytest.raises(SystemExit):
            a.raise_limit("Bash", 200)
        assert a.gov.verify_governance_integrity()[0]

    def test_three_noes_in_a_row_are_noticed_and_raising_starts_over(self, home):
        now = [1e9]
        log, a = Log(home), adv(home, clock=lambda: now[0])
        for _ in range(3):
            log.slices("Bash", 4, over=3); a.update(); a.decide(a.waiting()[0], stuck=False); now[0] += 90000
        assert a.refusals_in_a_row(a.boundary("Bash")) == 3
        a.raise_limit("Bash", 200)
        assert a.refusals_in_a_row(a.boundary("Bash")) == 0

    def test_two_at_once_are_refused(self, home):
        a = adv(home)
        with pytest.raises(SystemExit):
            adv(home)
        close(a)

    def test_the_whole_conversation(self, home, monkeypatch, capsys):
        log = Log(home); log.slices("Bash", 8, over=2); log.slices("WebFetch", 8, over=3)
        answers = iter(["x", "y", "it hung", "n", ""])
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        assert advise.main(["--home", str(home)]) == 0
        out = capsys.readouterr().out
        assert "[1 of 2]" in out and "Done." in out
        from scripts import advisory_report
        assert advisory_report.main([str(home / "decisions.jsonl")]) == 0
        s = json.loads(capsys.readouterr().out)
        assert (s["approved"], s["rejected"], s["waiting"]) == (1, 1, 0)

    def test_no_recording_yet_says_how_to_start(self, home, capsys):
        assert advise.main(["--home", str(home)]) == 0 and "install.py" in capsys.readouterr().out

    def test_nothing_but_three_files_is_left_in_the_folder(self, home):
        Log(home).slices("Bash", 8, over=2)
        a = adv(home); a.update(); a.decide(a.waiting()[0], stuck=True); close(a)
        assert sorted(p.name for p in home.iterdir()) == ["advisor-state.json", "calls.jsonl", "decisions.jsonl"]


def transcript(path, calls, together=()):
    """calls: (id, tool, start, seconds or None for no result, input). Ids listed in `together` share one message."""
    from datetime import datetime, timezone
    stamp = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")
    out = [{"type": "attachment", "timestamp": stamp(1e9)}, {"type": "user", "timestamp": stamp(1e9), "message": {"content": "hi"}}]
    for i, tool, t, s, inp in calls:
        out.append({"type": "assistant", "timestamp": stamp(t), "message": {
            "id": "m-both" if i in together else f"m-{i}", "content": [{"type": "tool_use", "id": i, "name": tool, "input": inp}]}})
        if s is not None:
            out.append({"type": "user", "timestamp": stamp(t + s), "message": {"content": [
                {"type": "tool_result", "tool_use_id": i, "is_error": False, "content": "OUTPUT-SECRET"}]}})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json\n" + "\n".join(map(json.dumps, out)) + "\n")


class TestTranscript:
    def test_times_come_out_and_content_does_not(self, tmp_path):
        transcript(tmp_path / "s.jsonl", [("a", "Bash", 1e9, 75.5, {"command": "SECRET"})])
        got = transcript_calls.read(tmp_path / "s.jsonl")
        assert got["calls"][1]["dur_ms"] == 75500 and got["calls"][1]["ok"] and "SECRET" not in json.dumps(got)

    def test_side_by_side_and_unfinished_calls_are_left_out(self, tmp_path):
        transcript(tmp_path / "s.jsonl", [("a", "Bash", 1e9, 90, {}), ("b", "Read", 1e9, 90, {}), ("c", "Bash", 1e9 + 99, 3, {}),
                                          ("d", "Bash", 1e9 + 200, None, {})], together=("a", "b"))
        got = transcript_calls.read(tmp_path / "s.jsonl")
        assert {r["id"] for r in got["calls"]} == {"c"} and got["shared"] == 2 and got["unfinished"] == 1

    def test_helper_agents_count_too(self, tmp_path):
        transcript(tmp_path / "s.jsonl", [("a", "Bash", 1e9, 2, {})])
        transcript(tmp_path / "s" / "subagents" / "agent-1.jsonl", [("z", "WebFetch", 1e9, 20, {})])
        assert {r["tool"] for r in transcript_calls.read(tmp_path / "s.jsonl")["calls"]} == {"Bash", "WebFetch"}

    def test_the_newest_main_transcript_is_the_running_session(self, tmp_path):
        for n, t in (("p/old.jsonl", 1), ("p/new.jsonl", 9), ("p/new/subagents/agent-x.jsonl", 99)):
            transcript(tmp_path / n, []); os.utime(tmp_path / n, (t, t))
        assert transcript_calls.newest(tmp_path).name == "new.jsonl"

    def test_the_cloud_way_from_transcript_to_saved_answer(self, tmp_path, capsys):
        t, h = tmp_path / "s.jsonl", tmp_path / "keep"
        calls = [(f"c{i}", "Bash", 1e9 + 1000 * i, 400 if i % 6 == 0 else 2, {"description": f"job {i}"}) for i in range(60)]
        transcript(t, calls)
        go = lambda *x: advise.main([*x, "--home", str(h)])
        assert go("--transcript", str(t), "--no-input") == 0
        out = capsys.readouterr().out
        assert "[1] Bash" in out and "400 s   job 6" in out                    # shown to the person ...
        assert "job" not in "".join(p.read_text() for p in h.iterdir())         # ... and never saved
        assert go("answer", "1", "real", "test", "runs") == 0 and "0 left" in capsys.readouterr().out
        size = (h / "calls.jsonl").stat().st_size
        assert go("--transcript", str(t), "--no-input") == 0                    # again: nothing is counted twice
        assert (h / "calls.jsonl").stat().st_size == size and "Nothing to decide" in capsys.readouterr().out
        from scripts import advisory_report
        assert advisory_report.main([str(h / "decisions.jsonl")] * 2) == 0
        assert json.loads(capsys.readouterr().out)["rejected"] == 2             # several logs make one table

    @pytest.mark.parametrize("bad", [["answer"], ["answer", "1"], ["answer", "0", "real"], ["answer", "1", "maybe"], ["raise", "Bash"]])
    def test_unclear_answers_are_refused(self, tmp_path, bad):
        with pytest.raises(SystemExit):
            advise.main([*bad, "--home", str(tmp_path)])

    def test_answering_what_is_not_there(self, tmp_path):
        with pytest.raises(SystemExit, match="no number 1"):
            advise.main(["answer", "1", "real", "--home", str(tmp_path)])
