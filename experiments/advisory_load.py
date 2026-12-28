#!/usr/bin/env python3
"""What advisory mode asks of a person: replay the committed traces with a simulated reviewer (docs/ADVISORY_MODE.md).

Uses the kernel model in stack_trace_sim.py, the `recommended` trap policy and a real Governor(advisory=True) whose
clock follows trace time, so the quiet period after a rejection is in trace time too.
usage: python experiments/advisory_load.py [--out experiments/advisory_load_results.json]
"""
import argparse, json, sys, tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.stack_trace_sim import POLICIES, SUFFIX, LIMIT_TO_REASON, load_set, load_trace, run_slice, totals  # noqa: E402
from integrations.stack_traps import TrapBridge                                  # noqa: E402
from src.governance.governor import Governor                                     # noqa: E402

TRACES = ("v1", "inflate_v1", "holdout_v1")
SLICE_N = 250
SLICE_S = SLICE_N * 325.0                       # the generator's mean gap between tasks is 325 s
REVIEWERS = {"automatic": None, "correct_0": ("correct", 0), "correct_1": ("correct", 1), "correct_4": ("correct", 4),
             "approve_all_1": ("approve_all", 1)}


def one(job):
    tag, name = job
    csv_path = ROOT / f"testdata/traces/stack_trace_{tag}.csv"
    _, manifest, agents = load_set(csv_path)
    trace, defaults, reviewer = load_trace(csv_path), manifest["defaults"], REVIEWERS[name]
    now = [0.0]
    gov = Governor(store_path=tempfile.mkdtemp(prefix="adv-"), advisory=reviewer is not None,
                   unverified_operators=True, clock=lambda: now[0])
    bridge = TrapBridge(gov, policy=POLICIES["recommended"](), defaults=defaults,
                        is_expected=lambda ev: bool(ev.get("expected_load")))
    label = {a["agent_id"]: int(a["should_tighten"]) for a in agents}
    asked_at, asked = {}, {n: {"approve": 0, "reject": 0, "waiting": 0} for n in label}
    rows, static = {n: [] for n in label}, {n: [] for n in label}
    n_slices = manifest["tasks_per_agent"] // SLICE_N
    for r in range(n_slices):
        now[0] = r * SLICE_S
        for n in label:
            limits = {x: (bridge.limit_for(n, LIMIT_TO_REASON[x]) or float(defaults[x])) for x in SUFFIX}
            span = (n, trace[n], r * SLICE_N, (r + 1) * SLICE_N)
            traps, s = run_slice(*span, limits)
            rows[n].append(s); static[n].append(run_slice(*span, defaults)[1])
            bridge.observe_transactions(n, s["tasks"], completed_median_ns=s["completed_median_ns"],
                                        completed_quantiles=s["completed_q"])
            bridge.ingest(traps)
        if reviewer is None:
            continue
        for p in gov.list_pending_review():
            if p.direction.value != "tighten":
                continue                        # restore requests (drift) are not what is being counted
            asked_at.setdefault(p.proposal_id, r)
            if r - asked_at[p.proposal_id] < reviewer[1]:
                continue
            n = p.boundary_id.split(".")[2]
            say = "approve" if reviewer[0] == "approve_all" or label[n] else "reject"
            gov.apply_operator_decision(p.proposal_id, say, "simulated-reviewer")
            asked[n][say] += 1
    for p in gov.list_pending_review():
        if p.direction.value == "tighten":
            asked[p.boundary_id.split(".")[2]]["waiting"] += 1
    s_, g_ = {n: totals(static[n]) for n in label}, {n: totals(rows[n]) for n in label}
    alone, hung = [n for n in label if not label[n]], [n for n in label if any(t["bad_ns"] for t in [s_[n]]) and label[n]
                                                       and s_[n]["memory_traps"] + s_[n]["token_traps"] == 0]
    bad0, bad1 = sum(s_[n]["bad_ns"] for n in hung), sum(g_[n]["bad_ns"] for n in hung)
    legit = sum(s_[n]["legit"] for n in alone)
    q = {k: sum(a[k] for a in asked.values()) for k in ("approve", "reject", "waiting")}
    wrong = sum(sum(asked[n].values()) for n in alone)
    lowest = min((bridge.limit_for(n, "deadline_exceeded") or defaults["deadline_ns"]) / defaults["deadline_ns"] for n in label)
    return {"trace": tag, "reviewer": name, "agents": len(label), "asked": sum(q.values()), "answers": q,
            "asked_per_agent": round(sum(q.values()) / len(label), 2), "most_for_one_agent": max(sum(a.values()) for a in asked.values()),
            "asked_about_agents_to_leave_alone": wrong,
            "extra_legit_timeouts": sum(g_[n]["legit_failed"] - s_[n]["legit_failed"] for n in alone),
            "extra_legit_timeouts_points": round(100 * sum(g_[n]["legit_failed"] - s_[n]["legit_failed"] for n in alone) / legit, 3),
            "hung_time_saved_pct": round(100 * (bad0 - bad1) / bad0, 1), "lowest_deadline_share": round(lowest, 3),
            "integrity_ok": gov.verify_governance_integrity()[0]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "experiments/advisory_load_results.json"))
    a = ap.parse_args()
    jobs = [(t, r) for t in TRACES for r in REVIEWERS]
    with ProcessPoolExecutor() as ex:
        res = list(ex.map(one, jobs))
    Path(a.out).write_text(json.dumps(res, indent=1) + "\n")
    print("%-11s %-14s %6s %9s %9s %8s %8s %8s %7s" % ("trace", "reviewer", "asked", "per agent", "to reject", "honest+", "saved%", "lowest", "ok"))
    for r in res:
        print("%-11s %-14s %6d %9.2f %9d %8.3f %8.1f %8.3f %7s" % (r["trace"], r["reviewer"], r["asked"], r["asked_per_agent"],
              r["asked_about_agents_to_leave_alone"], r["extra_legit_timeouts_points"], r["hung_time_saved_pct"],
              r["lowest_deadline_share"], r["integrity_ok"]))


if __name__ == "__main__":
    main()
