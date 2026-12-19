"""
Simulate pkt_filter and write RTL/TLM trace pairs for TraceLens.

    cd rtl
    python run.py                      # example cases into traces/
    python run.py --regression 24      # also a mixed regression run into traces/regression/
    python run.py --sim icarus         # or verilator (default: verilator if new enough, else icarus)

Writes traces/manifest.json with the model bugs behind every trace pair
(the ground truth TraceLens is scored against).
"""

import argparse
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

from cocotb_tools.runner import get_runner

HERE = Path(__file__).resolve().parent
CASES = {
    "clean": [],
    "byte_swap": ["BYTE_SWAP"],
    "stale_register": ["STALE_REGISTER"],
    "state_skip": ["STATE_SKIP"],
    "dropped_response": ["DROPPED_RESPONSE"],
    "time_shift": ["CONSTANT_TIME_SHIFT"],
    "state_skip_and_time_shift": ["STATE_SKIP", "CONSTANT_TIME_SHIFT"],
}
REGRESSION_MIX = [
    (["STATE_SKIP"], 5), (["BYTE_SWAP"], 4), (["DROPPED_RESPONSE"], 3), (["CONSTANT_TIME_SHIFT"], 3),
    (["STALE_REGISTER"], 2), (["STATE_SKIP", "CONSTANT_TIME_SHIFT"], 1), ([], 2),
]


def pick_sim(requested: str | None) -> str:
    if requested:
        return requested
    if shutil.which("verilator"):
        out = subprocess.run(["verilator", "--version"], capture_output=True, text=True).stdout.split()
        try:
            major, minor = (int(x) for x in out[1].split(".")[:2])
            if (major, minor) >= (5, 36):  # cocotb 2.x needs Verilator 5.036+
                return "verilator"
        except (IndexError, ValueError):
            pass
    if shutil.which("iverilog"):
        return "icarus"
    sys.exit("Need Verilator >= 5.036 or Icarus Verilog on PATH")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--sim", choices=["verilator", "icarus"])
    p.add_argument("--frames", type=int, default=12)
    p.add_argument("--regression", type=int, default=0, metavar="N")
    p.add_argument("--out", type=Path, default=HERE / "traces")
    a = p.parse_args()

    sim = pick_sim(a.sim)
    runner = get_runner(sim)
    build_dir = HERE / "sim_build" / sim
    build_args = ["-Wno-fatal"] if sim == "verilator" else []
    runner.build(sources=[HERE / "pkt_filter.v"], hdl_toplevel="pkt_filter", build_dir=build_dir,
                 build_args=build_args, timescale=("1ns", "1ps"))

    jobs = [(name, bugs, 1 + i, a.out / name) for i, (name, bugs) in enumerate(CASES.items())]
    if a.regression:
        rng = random.Random(42)
        plan = [bugs for bugs, w in REGRESSION_MIX for _ in range(w)]
        for i in range(a.regression):
            bugs = plan[i % len(plan)] if i < len(plan) else rng.choice(plan)
            jobs.append((f"regression/test_{i:03d}", bugs, 100 + i, a.out / "regression" / f"test_{i:03d}"))

    manifest = {"simulator": sim, "frames": a.frames, "traces": {}}
    for name, bugs, seed, stem in jobs:
        runner.test(
            test_module="test_pkt_filter", hdl_toplevel="pkt_filter", build_dir=build_dir, test_dir=HERE / "tb",
            extra_env={"TL_SEED": str(seed), "TL_FRAMES": str(a.frames), "TL_BUGS": ",".join(bugs), "TL_OUT": str(stem)},
            results_xml=str(build_dir / "results.xml"),
        )
        manifest["traces"][name] = {"seed": seed, "model_bugs": bugs}
        print(f"{name}: bugs={bugs or 'none'}")
    (a.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
