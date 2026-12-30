"""
Deadline events from a kernel that really kills -> TrapBridge (P3-2 deadline contract v1, sections 3 to 5).

The sender (STACK-Kernel, stack-deadline-report) reads the kernel's signed run record and sends, for each stretch of it, one
event per governed run that passed its deadline and one row per agent with activity. This side saves first and confirms second:

- The only thing remembered per kernel is the last position saved, so a repeat is anything at or before it, a gap is anything
  that does not start exactly there, and neither memory grows with traffic. The sender asks for that position before it reads.
- The position, the per-agent rows and everything TrapBridge learned from them go to disk together, in one file replaced
  whole. A crash before that means the sender sends again from the old position; a crash after it means a duplicate, which
  changes nothing.
- Silence is never health. An agent is "healthy" only while its kernel's reports are recent and unbroken, no run is overdue,
  and its last run's end is known. Everything else is "unknown", with the reason.
- An event says who timed the run. Only origin "supervisor" reaches TrapBridge; "simulated" is kept apart and counted.

Nothing here tightens a limit: it refuses to start on a governor that is not in advisory mode, so TrapBridge can only
recommend, and a named person decides. Deadline events only: no token or memory event has a place in the contract.

What it does not show: that the sender is honest (it is whoever holds the token), or that an agent's name is true.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Callable, Dict, Optional

from integrations.stack_traps import TrapBridge, TrapPolicy, _agent_key

CONTRACT = 1
ORIGINS = ("supervisor", "simulated")
OUTCOMES = ("killed", "late", "unconfirmed")                     # the three a passed deadline can have
ENDS = ("finished", "failed", "cancelled", *OUTCOMES, "unknown")  # every way a governed run can end
MAX_EVENTS = 1000
START = {"segment": 1, "position": 0, "fingerprint": ""}
# TrapBridge wants a starting value for limits this contract does not cover. A kernel ignores a limit above its own
# configured one, so this can never be mistaken for a tightening.
_NOT_COVERED = float(2 ** 53)


class Refused(ValueError):
    """The batch was not taken and nothing changed."""


class OutOfStep(Refused):
    """The batch does not start where the saved record ends. `expected` is where it must start."""

    def __init__(self, message: str, expected: dict):
        super().__init__(message)
        self.expected = expected


class StateError(RuntimeError):
    """The saved state cannot be used or could not be written."""


def _count(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 2 ** 64


def _positive(v: Any) -> bool:
    return _count(v) and v > 0


def _name(v: Any) -> bool:
    """The kernel's own rule for a name. A stricter one here would block that kernel's record for good at the first odd name."""
    return isinstance(v, str) and 0 < len(v.encode("utf-8", "replace")) <= 128 and all(c >= " " and c != "\x7f" for c in v)


def _hex(n: int) -> Callable[[Any], bool]:
    return lambda v: isinstance(v, str) and len(v) == n and all(c in "0123456789abcdef" for c in v)


def _or_none(check: Callable[[Any], bool]) -> Callable[[Any], bool]:
    return lambda v: v is None or check(v)


_POSITION = {"segment": _positive, "position": _count, "fingerprint": lambda v: v == "" or _hex(64)(v)}
_BATCH = {"contract": lambda v: _count(v) and v == CONTRACT, "kernel_id": _name, "origin": lambda v: v in ORIGINS,
          "from": lambda v: isinstance(v, dict), "to": lambda v: isinstance(v, dict),
          "events": lambda v: isinstance(v, list) and len(v) <= MAX_EVENTS,
          "agents": lambda v: isinstance(v, list) and len(v) <= MAX_EVENTS}
_EVENT = {"event_id": _hex(32), "position": _positive, "fingerprint": _hex(64), "agent_id": _name, "permit": _hex(64),
          "approved_ns": _positive, "governed_ns": _or_none(_count), "governed_version": _count,
          "confirmed": lambda v: isinstance(v, bool), "applied_ns": _positive, "elapsed_ns": _count,
          "outcome": lambda v: v in OUTCOMES, "origin": lambda v: v in ORIGINS, "recorded_at_ms": _count}
_AGENT = {"agent_id": _name, **{e: _count for e in ENDS}, "open": _count, "overdue": _count,
          "last_end": _or_none(lambda v: v in ENDS), "finished_median_ns": _or_none(_count)}


def _shape(what: str, v: Any, fields: Dict[str, Callable[[Any], bool]]) -> dict:
    """Exactly these fields, each valid. Nothing is guessed, defaulted or ignored."""
    if not isinstance(v, dict):
        raise Refused(f"{what} is not an object")
    if set(v) != set(fields):
        raise Refused(f"{what}: missing {sorted(set(fields) - set(v))}, not in the contract {sorted(set(v) - set(fields))}"[:300])
    for k, ok in fields.items():
        try:
            good = ok(v[k])
        except TypeError:                                         # an unhashable or odd type where a word belongs
            good = False
        if not good:
            raise Refused(f"{what}: {k} is not valid")
    return v


def _checked(batch: Any) -> dict:
    """The batch if every part of it keeps the contract and its parts agree with each other."""
    if isinstance(batch, dict) and batch.get("contract") != CONTRACT:
        raise Refused(f"unknown contract version {str(batch.get('contract'))[:20]!r}")
    b = _shape("batch", batch, _BATCH)
    start, end = _shape("from", b["from"], _POSITION), _shape("to", b["to"], _POSITION)
    moved = end["segment"] == start["segment"] + 1 and end["position"] == 0 and end["fingerprint"] == ""
    if not moved and (end["segment"] != start["segment"] or end["position"] < start["position"]):
        raise Refused("the batch ends before it starts")
    for p in (start, end):
        if (p["position"] == 0) != (p["fingerprint"] == ""):
            raise Refused("a position and its fingerprint do not belong together")
    if end["position"] == start["position"] and not moved and end != start:
        raise Refused("one position with two fingerprints")
    rows = {}
    for r in b["agents"]:
        _shape("agent row", r, _AGENT)
        if r["agent_id"] in rows:
            raise Refused("two rows for one agent")
        if r["overdue"] > r["open"]:
            raise Refused("agent row: more overdue than open")
        if (r["last_end"] is not None) != any(r[e] for e in ENDS) or (r["last_end"] and not r[r["last_end"]]):
            raise Refused("agent row: last_end does not match the counts")
        rows[r["agent_id"]] = {**r, "_seen": dict.fromkeys(OUTCOMES, 0)}
    if start == end and (b["events"] or any(r[e] for r in rows.values() for e in ENDS)):
        raise Refused("runs that ended nowhere: the batch covers no record")
    if moved and b["events"]:
        raise Refused("a move to the next file carries no events")
    last, ids = start["position"], set()
    for e in b["events"]:
        _shape("event", e, _EVENT)
        if e["origin"] != b["origin"]:
            raise Refused("an event's origin differs from its batch's")
        if not last < e["position"] <= end["position"] or e["event_id"] in ids:
            raise Refused("events are out of order, repeated or outside the batch")
        last = e["position"]
        ids.add(e["event_id"])
        limit = e["approved_ns"] if e["governed_ns"] is None else None
        if e["applied_ns"] > e["approved_ns"] or (limit is not None and e["applied_ns"] != limit):
            raise Refused("event: the run was given a deadline its own facts do not allow")
        if e["elapsed_ns"] < e["applied_ns"]:
            raise Refused("event: the deadline had not passed")
        if e["agent_id"] not in rows:
            raise Refused("an event for an agent with no row")
        rows[e["agent_id"]]["_seen"][e["outcome"]] += 1
    if any(r["_seen"][o] != r[o] for r in rows.values() for o in OUTCOMES):
        raise Refused("the events and the agent rows disagree")
    return b


class DeadlineIntake:
    def __init__(self, governor, path: str, *, max_age_s: float = 60.0, policy: Optional[TrapPolicy] = None,
                 max_agents: int = 256, max_kernels: int = 16, clock: Callable[[], float] = time.monotonic):
        if not governor.advisory:
            raise ValueError("deadline events need a governor in advisory mode: nothing may tighten on its own")
        if not max_age_s > 0:
            raise ValueError("max_age_s must be above 0")
        self.gov, self.path, self.max_age_s, self.clock = governor, str(path), float(max_age_s), clock
        self.max_agents, self.max_kernels = max_agents, max_kernels
        policy = policy or TrapPolicy(reasons=("deadline_exceeded",))
        if policy.reasons != ("deadline_exceeded",):
            raise ValueError("the contract covers the deadline only")
        self.bridge = TrapBridge(governor, policy=policy, source="kernel-deadline-events", max_agents=max_agents, defaults={
            "deadline_ns": _NOT_COVERED, "tokens_capacity": _NOT_COVERED, "memory_capacity_bytes": _NOT_COVERED})
        self.kernels: Dict[str, dict] = {}        # "origin/kernel id" -> {"at": position, "agents": {...}, "untracked": n}
        self.refused = 0                          # batches not taken since this process started
        self._heard: Dict[str, float] = {}        # when each kernel last reported; not saved, so a restart starts unknown
        self._broken: Dict[str, str] = {}         # why a kernel's record cannot be followed right now
        self._failed = None                       # set when a save failed: what is in memory is then ahead of the disk
        self._load()

    # ---------- disk ----------
    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                state = json.load(f)
        except FileNotFoundError:
            return                                # the sender will start again from the beginning
        except (OSError, ValueError) as e:
            raise StateError(f"the saved deadline events cannot be read: {e}") from e
        if not isinstance(state, dict) or state.get("version") != 1:
            raise StateError("the saved deadline events have an unknown version")
        try:
            self.kernels = state["kernels"]
            self.bridge.import_state(state["bridge"])
            for agent in self.bridge._agents:
                self.gov.boundaries.get_boundary(self.bridge.boundary_id(agent, "deadline_ns"))
        except KeyError as e:
            raise StateError(f"the saved deadline events do not fit this governor's history ({e}); "
                             "they belong with the audit log they were saved beside") from e

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "kernels": self.kernels, "bridge": self.bridge.export_state()}, f,
                          separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            d = os.open(os.path.dirname(os.path.abspath(self.path)), os.O_RDONLY)
            try:
                os.fsync(d)
            finally:
                os.close(d)
        except OSError as e:
            self._failed = f"saving failed: {e}"
            raise StateError(self._failed) from e

    # ---------- in ----------
    def position(self, kernel_id: str, origin: str = "supervisor") -> dict:
        """Where the next batch must start."""
        if not _name(kernel_id) or origin not in ORIGINS:
            raise Refused("no such kernel or origin")
        k = self.kernels.get(f"{origin}/{kernel_id}")
        return dict(k["at"] if k else START)

    def accept(self, batch: Any, source: str = "kernel-deadline-events", credential: Optional[str] = None) -> dict:
        """Take one batch. Returning means it is on disk (or was already). Raises Refused, OutOfStep or StateError."""
        if self._failed:
            raise StateError(f"{self._failed}; restart to go on from what was saved")
        try:
            b = _checked(batch)
            key = f"{b['origin']}/{b['kernel_id']}"
            k = self.kernels.get(key)
            if k is None and len(self.kernels) >= self.max_kernels:
                raise Refused(f"already following {self.max_kernels} kernels")
            at = k["at"] if k else START
            if b["from"] != at:
                order = lambda p: (p["segment"], p["position"])
                if order(b["from"]) < order(at) and order(b["to"]) <= order(at) and \
                        (order(b["to"]) != order(at) or b["to"] == at):
                    return {"saved": dict(at), "duplicate": True}  # says nothing about now, so it is not a sign of life
                same = order(b["from"]) == order(at)
                self._broken[key] = "the kernel's record was changed" if same else "events are missing"
                raise OutOfStep(f"the batch does not start where the saved record ends ({self._broken[key]})", dict(at))
        except Refused:
            self.refused += 1
            raise
        if k is None:
            k = self.kernels[key] = {"at": dict(START), "agents": {}, "untracked": 0}
        try:
            for r in b["agents"]:
                self._row(k, r)
            if b["origin"] == "supervisor":
                self._learn(b, source, credential)
            moved = b["from"] != b["to"]
            k["at"] = dict(b["to"])
            if moved or b["agents"]:
                self._save()
        except StateError:
            raise
        except Exception as e:                    # half taken in memory, nothing on disk: go no further on it
            self._failed = f"taking a batch failed: {type(e).__name__}"
            raise StateError(self._failed) from e
        self._heard[key] = self.clock()
        self._broken.pop(key, None)
        return {"saved": dict(k["at"]), "duplicate": False}

    def _row(self, k: dict, r: dict) -> None:
        row = k["agents"].get(r["agent_id"])
        if row is None:
            if sum(len(x["agents"]) for x in self.kernels.values()) >= self.max_agents:
                k["untracked"] += 1               # counted, and the agent reads "unknown" because it has no row
                return
            row = k["agents"][r["agent_id"]] = {**dict.fromkeys(ENDS, 0), "open": 0, "overdue": 0, "last_end": None}
        for e in ENDS:
            row[e] += r[e]
        row["open"], row["overdue"] = r["open"], r["overdue"]
        row["last_end"] = r["last_end"] or row["last_end"]

    def _learn(self, b: dict, source: str, credential: Optional[str]) -> None:
        self.bridge.source, self.bridge.credential = source, credential
        for r in b["agents"]:
            self.bridge.observe_transactions(r["agent_id"], sum(r[e] for e in ENDS), r["finished_median_ns"])
        kernel = hashlib.sha256(b["kernel_id"].encode()).hexdigest()[:16]  # a long name would not fit the governor's key
        # Only a confirmed kill is a trap. A late finish was not killed, and an unconfirmed kill is not known to be one.
        self.bridge.ingest({
            "trap_id": f"{kernel}:{e['event_id']}", "agent_id": e["agent_id"], "trap_reason": "deadline_exceeded",
            "trap_outcome": "TERMINAL_BREACH", "nanoseconds_since_deadline": e["elapsed_ns"] - e["applied_ns"],
            "context": {"deadline_ns": e["approved_ns"]}} for e in b["events"] if e["outcome"] == "killed")

    # ---------- out ----------
    def _why_unknown(self, key: str, row: Optional[dict]) -> Optional[str]:
        heard = self._heard.get(key)
        if self._failed:
            return self._failed
        if key in self._broken:
            return self._broken[key]
        if heard is None:
            return "no report since this service started"
        if self.clock() - heard > self.max_age_s:
            return f"no report for over {self.max_age_s:g} s"
        if row is None:
            return "this agent is not tracked"
        if row["overdue"]:
            return "a run is past its deadline and its end was not recorded"
        if row["last_end"] in ("unconfirmed", "unknown"):
            return "its last run may still be running" if row["last_end"] == "unconfirmed" else "how its last run ended is not known"
        return None

    def agent_state(self, kernel_id: str, agent_id: str) -> dict:
        key = f"supervisor/{kernel_id}"
        why = self._why_unknown(key, self.kernels.get(key, {"agents": {}})["agents"].get(agent_id))
        return {"state": "unknown", "why": why} if why else {"state": "healthy"}

    def status(self) -> dict:
        """Everything known, simulated kernels apart from real ones."""
        out: dict = {"contract": CONTRACT, "refused": self.refused, **{o: {} for o in ORIGINS}}
        for key, k in self.kernels.items():
            origin, kernel_id = key.split("/", 1)
            rows = {}
            for agent, row in k["agents"].items():
                why = self._why_unknown(key, row)
                rows[agent] = {**row, "state": "unknown" if why else "healthy", "why": why, "limit_key": _agent_key(agent)}
            out[origin][kernel_id] = {"at": k["at"], "agents": rows, "untracked": k["untracked"]}
        return out
