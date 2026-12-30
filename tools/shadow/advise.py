#!/usr/bin/env python3
"""Turn your recorded Claude Code tool calls into recommendations you say yes or no to. Nothing is ever stopped or slowed.

  python3 tools/shadow/advise.py                    read new recordings, then ask about anything found
  python3 tools/shadow/advise.py --no-input         the same, but only list what is waiting
  python3 tools/shadow/advise.py answer 1 real "test runs"     answer number 1 of that list: stuck, or real (work)
  python3 tools/shadow/advise.py raise Bash 300     you raise one tool's time limit yourself (seconds)
  python3 tools/shadow/advise.py --transcript auto --home DIR --no-input      no recorder: use this session's own transcript
  python3 scripts/advisory_report.py ~/.stack_shadow/decisions.jsonl --csv decisions.csv      your answers as data

Each tool gets a time limit that exists only on paper (60 s; 15 minutes for subagents). When a tool's calls run past it often
enough, the trap policy recommends a tighter one, and you say whether those calls were really stuck. Your answers are the
first real data on whether that policy is any good (docs/ADVISORY_MODE.md, "On your own Claude Code sessions").

Needs numpy, and either shadow_hook.py installed (tools/shadow/install.py) or --transcript (cloud sessions, see CLOUD.md).
Everything stays in ~/.stack_shadow on this computer, or in --home."""
from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import transcript_calls
try:
    from integrations.stack_traps import TrapBridge, TrapPolicy, _agent_key
    from src.governance.governor import Governor
except ModuleNotFoundError as e:
    if e.name != "numpy":
        raise
    sys.exit("This needs numpy. One way that leaves your system Python alone:\n"
             "  python3 -m venv ~/.stack_shadow/venv && ~/.stack_shadow/venv/bin/pip install numpy\n"
             "  ~/.stack_shadow/venv/bin/python tools/shadow/advise.py")

SLICE = 25                                    # calls of one tool per report to the policy
DEFAULT_S = 60.0
LIMIT_S = {"Agent": 900.0, "Task": 900.0}     # subagents: minutes are normal
WAITS_FOR_A_PERSON = {"AskUserQuestion", "ExitPlanMode", "EnterPlanMode"}   # their duration is yours, not the tool's
NS = 1e9


def policy() -> TrapPolicy:
    """The `recommended` policy of experiments/stack_trace_sim.py: the thing being tested here."""
    return TrapPolicy(min_rate=0.01, drift_factor=1.5, drift_recent_reports=1, drift_excess=True,
                      reasons=("deadline_exceeded",))


class Advisor:
    def __init__(self, home, calls=None, clock=time.time):
        self.home = Path(home)
        self.calls = Path(calls) if calls else self.home / "calls.jsonl"
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = os.open(self.home, os.O_RDONLY)          # the folder itself, so no lock file is left in it
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("Another advise.py is already running.")
        self.state_path = self.home / "advisor-state.json"
        self.state = {"version": 1, "offset": 0, "started": 0, "ended": 0, "untimed": 0, "tools": {}, "bridges": {}}
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        # unverified_operators: on your own computer nothing stops you being "you", so the log says identity_verified=false
        # instead of pretending that a secret stored beside it proves something.
        self._scratch = tempfile.TemporaryDirectory(prefix="advise-")    # the event store repeats what the audit log holds
        self.gov = Governor(store_path=self._scratch.name, audit_path=str(self.home / "decisions.jsonl"),
                            advisory=True, unverified_operators=True, clock=clock)
        self.bridges = {}

    def close(self):
        os.close(self._lock)
        self._scratch.cleanup()

    def take_transcript(self, path) -> dict:
        """Write the finished calls of a transcript that are not in our recording yet, in the recorder's own format."""
        got, have = transcript_calls.read(path), set()
        if self.calls.exists():
            for line in self.calls.read_text(encoding="utf-8").splitlines():
                try:
                    have.add(json.loads(line)["id"])
                except (ValueError, KeyError, TypeError):
                    continue
        with open(self.calls, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in got["calls"] if r["id"] not in have)
        return got

    # ---------- limits ----------
    def default_s(self, tool):
        return LIMIT_S.get(tool, DEFAULT_S)

    def boundary(self, tool):
        return f"stack.agent.{_agent_key(tool)}.deadline_ns"

    def limit_s(self, tool):
        try:
            return float(self.gov.boundaries.get_boundary(self.boundary(tool)).current_limit) / NS
        except KeyError:
            return self.default_s(tool)

    def bridge(self, tool):
        """One bridge per starting limit, because a bridge judges drift against a single configured deadline."""
        key = str(self.default_s(tool))
        if key not in self.bridges:
            b = TrapBridge(self.gov, policy=policy(), source="claude-code", describe=self.describe, defaults={
                "deadline_ns": float(key) * NS, "tokens_capacity": 1, "memory_capacity_bytes": 1})
            if key in self.state["bridges"]:
                b.import_state(self.state["bridges"][key])
            self.bridges[key] = b
        return self.bridges[key]

    # ---------- reading ----------
    def _new_ends(self):
        st = self.state
        if not self.calls.exists():
            return []
        if self.calls.stat().st_size < st["offset"]:
            st["offset"] = 0                                 # the recording was started afresh
        with open(self.calls, "rb") as f:
            f.seek(st["offset"])
            data = f.read()
        data = data[:data.rfind(b"\n") + 1]                  # a line still being written waits for next time
        st["offset"] += len(data)
        ends = {}
        for line in data.splitlines():
            try:
                r = json.loads(line)
                kind, tool, ms = r["t"], r["tool"], r.get("dur_ms")
                call = {"id": str(r["id"]), "ts": float(r["ts"])}
            except (ValueError, KeyError, TypeError):
                continue
            if kind == "start":
                st["started"] += 1
            elif kind == "end" and call["id"] and isinstance(tool, str) and tool:
                st["ended"] += 1
                if not isinstance(ms, (int, float)) or isinstance(ms, bool) or not 0 <= ms < 1e12:
                    st["untimed"] += 1                       # written before the hook kept Claude Code's own timing
                elif tool not in WAITS_FOR_A_PERSON:
                    ends[call["id"]] = {**call, "tool": tool, "s": ms / 1000.0}
        return sorted(ends.values(), key=lambda c: c["ts"])

    def describe(self, tool):
        t = self.state["tools"][tool]
        longest = sorted(t["over"], key=lambda c: -c[1])[:10]
        return {"tool": tool, "limit_s": round(self.limit_s(tool), 3), "calls_seen": t["seen"], "calls_since_last": t["since"],
                "over_limit": t["over_n"], "typical_s": t["typical_s"],
                "longest": [[round(ts), round(s, 1), i] for ts, s, i in longest]}

    def update(self) -> int:
        """Feed every full slice of new calls to the policy. Returns how many recommendations it made."""
        made = 0
        for c in self._new_ends():
            t = self.state["tools"].setdefault(c["tool"], {
                "waiting": [], "seen": 0, "since": 0, "over": [], "over_n": 0, "typical_s": None})
            t["waiting"].append([c["id"], c["ts"], c["s"]])
        for tool, t in self.state["tools"].items():
            while len(t["waiting"]) >= SLICE:
                chunk, t["waiting"] = t["waiting"][:SLICE], t["waiting"][SLICE:]
                made += self._slice(tool, t, chunk)
        self.save()
        return made

    def _slice(self, tool, t, chunk) -> int:
        limit = self.limit_s(tool)
        done = sorted(s for _i, _ts, s in chunk if s <= limit)
        over = [c for c in chunk if c[2] > limit]
        t["seen"] += len(chunk); t["since"] += len(chunk); t["over_n"] += len(over)
        t["over"] = (t["over"] + [[ts, s, i] for i, ts, s in over])[-200:]
        t["typical_s"] = round(statistics.median(s for _i, _ts, s in chunk), 2)
        b = self.bridge(tool)
        q = [max(1.0, done[int(p * (len(done) - 1) + 0.5)] * NS) for p in b.QUANTILE_POINTS] if done else None
        b.observe_transactions(tool, len(chunk), completed_quantiles=q,
                               completed_median_ns=max(1.0, done[len(done) // 2] * NS) if done else None)
        replies = b.ingest({"trap_id": i, "agent_id": tool, "trap_reason": "deadline_exceeded", "trap_outcome": "TERMINAL_BREACH",
                            "nanoseconds_since_deadline": int((s - limit) * NS)} for i, _ts, s in over)
        if not any(r.get("status") == "recommended" for r in replies):
            return 0
        t["since"], t["over"], t["over_n"] = 0, [], 0
        return 1

    def save(self):
        for key, b in self.bridges.items():
            self.state["bridges"][key] = b.export_state()
        tmp = self.state_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state_path)

    # ---------- deciding ----------
    def waiting(self):
        return [p for p in self.gov.list_pending_review() if p.direction.value == "tighten"
                and not self.gov._withdraw_if_stale(p.boundary_id)]

    def decide(self, proposal, stuck: bool, why=""):
        self.gov.apply_operator_decision(proposal.proposal_id, "approve" if stuck else "reject", getpass.getuser(), why)

    def raise_limit(self, tool, seconds):
        bid = self.boundary(tool)
        self.gov.ensure_boundary(bid, "agent_limit", self.default_s(tool) * NS)
        r = self.gov.request_loosening(bid, requested_by="claude-code", new_limit=seconds * NS, reason="raised by hand")
        if r["status"] != "pending_review":
            raise SystemExit(f"{tool}'s limit is already {self.limit_s(tool):g} s; this command only raises it.")
        self.gov.apply_operator_decision(r["proposal_id"], "approve_loosen", getpass.getuser(), "raised by hand")

    def refusals_in_a_row(self, boundary_id) -> int:
        """How often you said no since you last said yes to, or raised, this limit."""
        about = {e["payload"]["proposal_id"]: e["payload"]["boundary_id"]
                 for e in self.gov.audit.find("recommendation") + self.gov.audit.find("signal") if "proposal_id" in e["payload"]}
        n = 0
        for d in self.gov.authority.decisions:
            if d.decided_by != "system" and about.get(d.proposal_id) == boundary_id:
                n = n + 1 if d.result.value == "rejected" else 0
        return n


def plain(p, were=None) -> str:
    were = were or {}
    d = p.notes["evidence"]["detail"]
    lines = [f"{d['tool']}: {d['over_limit']} of the last {d['calls_since_last']} calls ran past {d['limit_s']:g} s. "
             f"A typical one takes {d['typical_s']:g} s."]
    lines += [f"    {time.strftime('%a %d %b, %H:%M', time.localtime(ts))}   {s:,.0f} s   {were.get(i, '')}".rstrip()
              for ts, s, i in d["longest"]]
    lines.append(f"  Suggestion: lower its limit from {p.current_value / NS:g} s to {p.proposed_value / NS:g} s. "
                 "On paper only: nothing gets stopped.")
    return "\n".join(lines)


def ask(prompt) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def summary(a) -> str:
    st, out = a.state, []
    out.append(f"{st['ended']} finished calls recorded; {max(0, st['started'] - st['ended'])} started with no ending recorded "
               "(cancelled, refused by you, or still running).")
    if st["untimed"]:
        out.append(f"{st['untimed']} were recorded by an older hook without usable timing and are not counted. "
                   "If this number grows, run tools/shadow/install.py again.")
    short = [f"{t} {len(v['waiting'])}/{SLICE}" for t, v in sorted(st["tools"].items()) if v["seen"] == 0]
    if short:
        out.append(f"Not enough calls yet to judge: {', '.join(short)}.")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", nargs="?", choices=["raise", "answer"])
    ap.add_argument("rest", nargs="*")
    ap.add_argument("--transcript", help="a session's transcript file, or auto for the session running here")
    ap.add_argument("--no-input", action="store_true", help="only list what is waiting")
    ap.add_argument("--home", default=os.path.expanduser("~/.stack_shadow"))
    ap.add_argument("--calls", default=os.environ.get("STACK_SHADOW_LOG"))
    a = ap.parse_args(argv)
    try:
        if a.action == "raise":
            (tool, seconds), number = (a.rest[0], float(a.rest[1])), 0
            if len(a.rest) != 2 or not 0 < seconds < 1e9:
                raise ValueError
        elif a.action == "answer":
            number, said, why = int(a.rest[0]), a.rest[1], " ".join(a.rest[2:])
            if number < 1 or said not in ("stuck", "real"):
                raise ValueError
    except (IndexError, ValueError):
        ap.error("use: raise TOOL SECONDS, or: answer NUMBER stuck|real [WHY]")
    adv = Advisor(a.home, a.calls)
    try:
        if a.action == "raise":
            adv.raise_limit(tool, seconds)
            print(f"{tool}'s limit is now {adv.limit_s(tool):g} s.")
            return 0
        if a.action == "answer":
            todo = adv.waiting()
            if number > len(todo):
                raise SystemExit(f"There is no number {number}; {len(todo)} waiting.")
            adv.decide(todo[number - 1], said == "stuck", why[:1000])
            print(f"Saved: {said}. {len(todo) - 1} left.")
            return 0
        return converse(adv, a)
    finally:
        adv.close()


def converse(adv, a) -> int:
    path = None
    if a.transcript:
        path = transcript_calls.newest() if a.transcript == "auto" else Path(a.transcript)
        got = adv.take_transcript(path)
        print(f"{got['shared']} calls left out because they ran side by side with others, so their own time is not known.")
    if not adv.calls.exists():
        print(f"Nothing recorded yet ({adv.calls} does not exist). Install the recorder with: python3 tools/shadow/install.py")
        return 0
    adv.update()
    print(summary(adv))
    todo = adv.waiting()
    if not todo:
        print("Nothing to decide.")
        return 0
    were = transcript_calls.what_they_were(path, {c[2] for p in todo for c in p.notes["evidence"]["detail"]["longest"]}) \
        if path else {}
    if a.no_input:
        print(f"\nWaiting for you ({len(todo)}):\n")
        print("\n\n".join(f"[{i}] {plain(p, were)}" for i, p in enumerate(todo, 1)))
        return 0
    for i, p in enumerate(todo, 1):
        print(f"\n[{i} of {len(todo)}] {plain(p, were)}")
        answer = ""
        while answer not in ("y", "n", "s"):
            answer = ask("  Were most of these stuck? y = stuck, n = real work, s = decide later: ").lower()[:1] or "s"
        if answer == "s":
            continue
        adv.decide(p, answer == "y", ask("  Why? (optional, Enter to skip): ")[:1000])
        tool = p.notes["evidence"]["detail"]["tool"]
        if answer == "n" and adv.refusals_in_a_row(p.boundary_id) >= 3:
            print(f"  You have said no to {tool} three times running. Its limit is probably too low for your work: "
                  f"advise.py raise {tool} {adv.limit_s(tool) * 3:g}")
    left = len(adv.waiting())
    print(f"\nDone. {left} left for later." if left else "\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
