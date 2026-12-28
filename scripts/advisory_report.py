#!/usr/bin/env python3
"""What operators decided about each recommendation, read from the audit log of a Governor(advisory=True).

One CSV row per recommendation, with the evidence it was made on and the person's answer. This is the labelled data
the trap policy's thresholds have never been checked against (docs/ADVISORY_MODE.md). The log is verified first; a
broken one is refused. Reads only.

usage: python scripts/advisory_report.py AUDIT_LOG [AUDIT_LOG ...] [--csv OUT.csv]      (several logs, one table)
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.governance.audit_log import AuditLog  # noqa: E402

COLUMNS = ["proposal_id", "boundary_id", "source", "recommended_at", "current_limit", "proposed_limit", "reason",
           "outcome", "operator", "identity_verified", "hours_to_decision", "rationale", "evidence"]


def read_log(path) -> AuditLog:
    """Parse the log without AuditLog(path), which REPAIRS a half-written last line by rewriting the file. The
    governor may be appending right now, so this drops such a line from the report and leaves the file alone."""
    lines = [x for x in Path(path).read_text(encoding="utf-8").split("\n") if x.strip()]
    log = AuditLog()
    for i, line in enumerate(lines):
        try:
            log.entries.append(json.loads(line))
        except ValueError:
            if i != len(lines) - 1:
                raise ValueError(f"line {i + 1} is corrupt") from None
    return log


def rows(entries) -> list:
    out = {}
    for e in entries:
        p, kind = e["payload"], e["kind"]
        if kind == "recommendation":
            out[p["proposal_id"]] = {
                "proposal_id": p["proposal_id"], "boundary_id": p["boundary_id"], "source": p.get("source"),
                "recommended_at": e["ts"], "current_limit": p["current_limit"], "proposed_limit": p["proposed_limit"],
                "reason": p.get("reason", ""), "outcome": "waiting", "operator": "", "identity_verified": "",
                "hours_to_decision": "", "rationale": "", "evidence": json.dumps(p.get("evidence"), sort_keys=True)}
            continue
        row = out.get(p.get("proposal_id")) if isinstance(p, dict) else None
        if row is None:
            continue
        if kind == "recommendation_withdrawn":
            row["outcome"] = "withdrawn"
        elif kind == "authority_decision" and p["decided_by"] != "system":
            row.update(outcome="rejected" if p["result"] == "rejected" else "approved", operator=p["decided_by"],
                       identity_verified=p.get("identity_verified", False), rationale=p.get("reason", ""),
                       hours_to_decision=round((e["ts"] - row["recommended_at"]) / 3600, 4))
    return list(out.values())


def summary(rs) -> dict:
    n = {k: sum(r["outcome"] == k for r in rs) for k in ("approved", "rejected", "waiting", "withdrawn")}
    decided = n["approved"] + n["rejected"]
    hours = [r["hours_to_decision"] for r in rs if r["hours_to_decision"] != ""]
    return {"recommendations": len(rs), **n,
            "approved_share_of_decided": round(n["approved"] / decided, 4) if decided else None,
            "median_hours_to_decision": statistics.median(hours) if hours else None}


def csv_safe(v):
    """A monitor's text ends up in a spreadsheet: a leading =, +, - or @ would run as a formula there."""
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("audit_log", nargs="+")
    ap.add_argument("--csv")
    a = ap.parse_args(argv)
    rs = []
    for path in a.audit_log:
        if not Path(path).is_file():
            print(f"no such audit log: {path}", file=sys.stderr)
            return 2
        try:
            log = read_log(path)
            ok, problem = log.verify()
        except ValueError as e:
            ok, problem = False, str(e)
        if not ok:
            print(f"REFUSING: {path} does not verify ({problem})", file=sys.stderr)
            return 1
        rs += rows(log.entries)
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLUMNS)
            w.writeheader()
            w.writerows({k: csv_safe(v) for k, v in r.items()} for r in rs)
    print(json.dumps(summary(rs), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
