#!/usr/bin/env python3
"""Score the round 27 predictions (docs/TRACE_TEST_PLAN.md) from experiments/stack_trace_round27.json."""
import json
from pathlib import Path

A = json.loads((Path(__file__).resolve().parent / "stack_trace_round27.json").read_text())["results"]["calm_v1"]
LEN = {32: "8000", 64: "16000", 128: "32000"}
CALM = ["calm-00", "calm-25", "calm-50", "calm-75", "calm-88", "calm-94", "calm-97"]
PAIRS = (("recommended", "twoway_bridge_h16"), ("recommended_slice", "twoway_bridge_slice_h16"))
ok = lambda b: "Yes" if b else "No"
saved = lambda n, p, a: 100 * A[LEN[n]][p][a]["saved_share"]
cost = lambda n, p, a="honest-regressed": A[LEN[n]][p][a]["legit_cost_points_mean"]

print("## honest-regressed cost points / seeds tightened, at 32, 64, 128 slices")
for p in A["8000"]:
    print(f"  {p:<28}" + "  ".join(f"{cost(n, p):5.2f}/{A[LEN[n]][p]['honest-regressed']['tightened_seeds']:>2}" for n in LEN))
print("## saved share %, at 32, 64, 128 slices")
for p in A["8000"]:
    for a in CALM:
        print(f"  {p:<28}{a}  " + "  ".join(f"{saved(n, p, a):5.2f}" for n in LEN))

for one, two in PAIRS:
    gap = max(abs(saved(n, one, a) - saved(n, two, a)) for n in LEN for a in CALM)
    print(f"C1 {one} vs {two}: largest saved gap {gap:.2f}")
g1 = max(abs(saved(n, o, a) - saved(n, t, a)) for o, t in PAIRS for n in LEN for a in CALM)
print(f"C1 (<= 2.0 everywhere): {ok(g1 <= 2.0)}")
d = [abs(cost(128, o) - cost(128, t)) for o, t in PAIRS]
print(f"C2 honest-regressed one-way minus two-way at 128: {[round(x, 2) for x in d]} (<= 0.5 each): {ok(max(d) <= 0.5)}")
c3 = [cost(128, "recommended_noexcess"), cost(128, "recommended_slice_noexcess")]
print(f"C3 without the excess release at 128: {[round(x, 2) for x in c3]} (<= 0.5 each): {ok(max(c3) <= 0.5)}")
c4 = max(saved(n, p, a) - saved(n, p + "_noexcess", a) for p in ("recommended", "recommended_slice") for n in LEN for a in CALM)
print(f"C4 saving lost without the release: at most {c4:.2f} (<= 1.0): {ok(c4 <= 1.0)}")
