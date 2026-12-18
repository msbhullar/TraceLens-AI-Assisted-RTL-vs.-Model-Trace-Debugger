"""
Root-cause mechanism benchmark.

Generates scenarios where the TLM model has a real bug mechanism (constant
time shift, byte swap, stale register, state skip, dropped response), alone
or two at once, and measures:

  * symptoms per bug      - how many findings one root cause produces
  * first divergence      - does the earliest finding point at the root transaction?
  * mechanism confirmed   - does the matching deterministic check pass?
  * false confirmations   - do checks for mechanisms that are NOT present pass?
  * findings explained    - share of findings accounted for by the passing checks

This is the baseline the M4/M5 agents are measured against: today a person
gets a flat list of findings and has to work out the cause themselves.

Usage (from backend/):
    python -m evals.mechanism_eval
    python -m evals.mechanism_eval --seeds 5 --jitter 0     # quick run
    python -m evals.mechanism_eval --out evals/results
"""

import argparse
import itertools
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Sequence

from app.parser.mechanism_generator import BugMechanism, generate_mechanism_pair
from app.store import ScenarioStore
from app.tools.checks import CHECKS, run_check

from evals.dataset import apply_timing_jitter

CHECK_FOR: Dict[BugMechanism, str] = {
    BugMechanism.CONSTANT_TIME_SHIFT: "constant_time_shift",
    BugMechanism.BYTE_SWAP: "byte_swap",
    BugMechanism.STALE_REGISTER: "stale_register",
    BugMechanism.STATE_SKIP: "state_skip",
    BugMechanism.DROPPED_RESPONSE: "missing_after_annotation",
}

# Both of these corrupt the same register; combined they produce a value that is
# neither a clean swap nor a clean stale read, so they're left out of two-bug cases.
_EXCLUDED_PAIRS = {frozenset({BugMechanism.BYTE_SWAP, BugMechanism.STALE_REGISTER})}


@dataclass
class MechScore:
    group: str
    findings: int
    fd_on_root: bool
    confirmed: int  # labelled mechanisms whose check passed
    labelled: int
    false_confirmations: int
    explained_fraction: float


def _two_bug_combos() -> List[Sequence[BugMechanism]]:
    return [
        c
        for c in itertools.combinations(list(BugMechanism), 2)
        if frozenset(c) not in _EXCLUDED_PAIRS
    ]


def score_one(store: ScenarioStore, rtl: str, tlm: str, labels, group: str) -> MechScore:
    sc = store.add(rtl, tlm)
    results = {name: run_check(sc, name) for name in CHECKS}
    passed = {name for name, r in results.items() if r.get("passed")}
    expected = {CHECK_FOR[l.mechanism] for l in labels}

    fd = sc.result.localization.first_divergence
    fd_on_root = bool(labels) and fd is not None and labels[0].root_txn_id in fd.finding.txn_ids

    finding_txns = [f.txn_ids[0] for f in sc.result.findings]
    explained = set().union(*(set(results[n]["explains"]) for n in passed)) if passed else set()
    frac = (
        sum(t in explained for t in finding_txns) / len(finding_txns) if finding_txns else 1.0
    )
    return MechScore(
        group=group,
        findings=len(finding_txns),
        fd_on_root=fd_on_root,
        confirmed=len(expected & passed),
        labelled=len(expected),
        false_confirmations=len(passed - expected),
        explained_fraction=frac,
    )


def run(seeds: int, two_bug_seeds: int, clean: int, n_frames: int, jitter_ns: int) -> Dict[str, object]:
    store = ScenarioStore(max_items=10_000)
    scores: List[MechScore] = []
    base = 5000

    for mech in BugMechanism:
        for i in range(seeds):
            rtl, tlm, labels = generate_mechanism_pair([mech], n_frames=n_frames, seed=base + i)
            tlm = apply_timing_jitter(tlm, jitter_ns, base + i)
            scores.append(score_one(store, rtl, tlm, labels, mech.value))

    for combo in _two_bug_combos():
        for i in range(two_bug_seeds):
            rtl, tlm, labels = generate_mechanism_pair(list(combo), n_frames=n_frames, seed=base + i)
            tlm = apply_timing_jitter(tlm, jitter_ns, base + i)
            scores.append(score_one(store, rtl, tlm, labels, "TWO_BUGS"))

    for i in range(clean):
        rtl, tlm, labels = generate_mechanism_pair([], n_frames=n_frames, seed=base + i)
        tlm = apply_timing_jitter(tlm, jitter_ns, base + i)
        scores.append(score_one(store, rtl, tlm, labels, "CLEAN"))

    groups: Dict[str, List[MechScore]] = defaultdict(list)
    for s in scores:
        groups[s.group].append(s)

    def agg(ss: List[MechScore]) -> Dict[str, object]:
        n = len(ss)
        labelled = sum(s.labelled for s in ss)
        return {
            "scenarios": n,
            "mean_findings": sum(s.findings for s in ss) / n,
            "fd_on_root": (sum(s.fd_on_root for s in ss) / n) if labelled else None,
            "mechanism_confirmed": (sum(s.confirmed for s in ss) / labelled) if labelled else None,
            "false_confirmations_per_scenario": sum(s.false_confirmations for s in ss) / n,
            "findings_explained": sum(s.explained_fraction for s in ss) / n,
        }

    order = [m.value for m in BugMechanism] + ["TWO_BUGS", "CLEAN"]
    buggy = [s for s in scores if s.group != "CLEAN"]
    return {
        "config": {
            "seeds_per_mechanism": seeds,
            "two_bug_seeds_per_combo": two_bug_seeds,
            "two_bug_combos": len(_two_bug_combos()),
            "clean": clean,
            "n_frames": n_frames,
            "tlm_jitter_ns": jitter_ns,
            "total_scenarios": len(scores),
        },
        "overall": agg(buggy),
        "groups": {g: agg(groups[g]) for g in order if g in groups},
    }


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def to_markdown(summaries: List[Dict[str, object]]) -> str:
    c = summaries[0]["config"]
    lines = [
        "# TraceLens root-cause mechanism benchmark",
        "",
        f"Per profile: {c['seeds_per_mechanism']} seeds x 5 mechanisms, {c['two_bug_seeds_per_combo']} seeds x "
        f"{c['two_bug_combos']} two-bug combinations, {c['clean']} clean scenarios; {c['n_frames']} protocol "
        "frames each. Generated by `python -m evals.mechanism_eval --out evals/results`.",
        "",
        "- **Mean findings**: symptoms the engine reports per scenario (one bug usually causes many).",
        "- **First divergence on root**: the earliest finding is the root-cause transaction.",
        "- **Mechanism confirmed**: the matching deterministic check passes.",
        "- **False confirmations**: checks for absent mechanisms that pass, per scenario.",
        "- **Findings explained**: share of findings accounted for by the passing checks.",
        "",
        "## Overall (all buggy scenarios)",
        "",
        "| Metric | " + " | ".join(_profile(s) for s in summaries) + " |",
        "|---|" + "---|" * len(summaries),
    ]
    rows = [
        ("Mean findings per scenario", "mean_findings", lambda v: f"{v:.1f}"),
        ("First divergence on root transaction", "fd_on_root", _pct),
        ("Mechanism confirmed by check", "mechanism_confirmed", _pct),
        ("False confirmations per scenario", "false_confirmations_per_scenario", lambda v: f"{v:.2f}"),
        ("Findings explained by passing checks", "findings_explained", _pct),
    ]
    for title, key, fmt in rows:
        lines.append(f"| {title} | " + " | ".join(fmt(s["overall"][key]) for s in summaries) + " |")

    for s in summaries:
        lines += [
            "",
            f"## By mechanism: {_profile(s)}",
            "",
            "| Mechanism | Scenarios | Mean findings | FD on root | Confirmed | False conf. | Explained |",
            "|---|---|---|---|---|---|---|",
        ]
        for g, a in s["groups"].items():
            lines.append(
                f"| {g} | {a['scenarios']} | {a['mean_findings']:.1f} | {_pct(a['fd_on_root'])} | "
                f"{_pct(a['mechanism_confirmed'])} | {a['false_confirmations_per_scenario']:.2f} | "
                f"{_pct(a['findings_explained'])} |"
            )
    lines.append("")
    return "\n".join(lines)


def _profile(s: Dict[str, object]) -> str:
    j = s["config"]["tlm_jitter_ns"]
    return "Exact TLM timestamps" if j == 0 else f"TLM jitter 0-{j} ns"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--seeds", type=int, default=30, help="seeds per single mechanism")
    p.add_argument("--two-bug-seeds", type=int, default=10, help="seeds per two-bug combination")
    p.add_argument("--clean", type=int, default=30)
    p.add_argument("--frames", type=int, default=12)
    p.add_argument("--jitter", default="0,50,150")
    p.add_argument("--out", type=Path)
    a = p.parse_args()

    jitters = [int(j) for j in a.jitter.split(",") if j.strip()]
    summaries = [run(a.seeds, a.two_bug_seeds, a.clean, a.frames, j) for j in jitters]
    md = to_markdown(summaries)
    print(md)
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "mechanisms.md").write_text(md)
        (a.out / "mechanisms.json").write_text(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main()
