#!/usr/bin/env python3
"""Round 27: round 15a again with identical interpretation rules on both sides (docs/TRACE_TEST_PLAN.md, round 27).

usage: python experiments/stack_trace_round27.py [--seeds 20] [--seed-base 27000] [--workers N] [--out PATH]
"""
import argparse, json, os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import stack_trace_round15 as r15

POLICIES = ("recommended", "recommended_slice", "twoway_bridge_h16", "twoway_bridge_slice_h16",
            "recommended_noexcess", "recommended_slice_noexcess", "twoway_h16")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=20); ap.add_argument("--seed-base", type=int, default=27000)
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 2); ap.add_argument("--out", default=None)
    a = ap.parse_args()
    seeds = [a.seed_base + i for i in range(1, a.seeds + 1)]
    jobs = [("calm_v1", s, n * r15.SLICE, POLICIES) for n in r15.LENGTH_SLICES for s in seeds]
    with ProcessPoolExecutor(a.workers) as ex:
        runs = list(ex.map(r15.job, jobs))
    out = {"seeds": seeds, "policies": list(POLICIES), "results": r15.aggregate(runs)}
    path = a.out or str(Path(__file__).resolve().parent / "stack_trace_round27.json")
    Path(path).write_text(json.dumps(out, indent=1))
    print("wrote", path)


if __name__ == "__main__":
    main()
