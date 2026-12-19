"""
Batch (regression run) clustering benchmark.

Builds a synthetic regression run where several tests share each bug, then
compares three ways of grouping the failures by root cause:

  first-divergence  group by the mechanism guessed from each test's first divergence
  triage-every-test run the verified triage on every test, group by verified mechanisms
  supervisor        triage one representative per group, confirm the rest in code

Metrics
  label accuracy    test lands in a cluster labelled with its true mechanism set (CLEAN for clean)
  wrong confirmed   test lands in a cluster labelled with a mechanism set that is not its own
  unconfirmed       test left for a human
  ARI               adjusted Rand index of clusters vs ground truth (1 = identical grouping)
  agent runs        Investigator runs per test (the cost driver with a real LLM)

Usage (from backend/):
    python -m evals.batch_eval                                  # rule policy, no key
    python -m evals.batch_eval --provider openai --out evals/results
"""

import argparse
import json
import random
from collections import Counter
from math import comb
from pathlib import Path
from typing import Any, Dict, List, Optional

import anyio

from agents.batch import CLEAN, UNCONFIRMED, run_batch
from agents.llm import make_provider
from agents.policy import RulePolicyProvider
from app.parser.mechanism_generator import BugMechanism as B
from app.parser.mechanism_generator import generate_mechanism_pair
from app.store import ScenarioStore

from evals.agent_eval import fd_rule_report
from evals.dataset import apply_timing_jitter

# (mechanisms, share of failing tests). Bugs in a real regression are skewed: a few hit many tests.
MIX = [
    ([B.STATE_SKIP], 0.22),
    ([B.BYTE_SWAP], 0.16),
    ([B.DROPPED_RESPONSE], 0.14),
    ([B.CONSTANT_TIME_SHIFT], 0.14),
    ([B.STALE_REGISTER], 0.10),
    ([B.STATE_SKIP, B.CONSTANT_TIME_SHIFT], 0.08),
    ([B.BYTE_SWAP, B.DROPPED_RESPONSE], 0.06),
    ([], 0.10),
]


def truth_label(mechs: List[B]) -> str:
    return "+".join(sorted(m.value for m in mechs)) if mechs else CLEAN


def build_run(n: int, jitter_ns: int, seed: int) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    tests = []
    for i in range(n):
        mechs = rng.choices([m for m, _ in MIX], weights=[w for _, w in MIX])[0]
        s = seed * 1000 + i
        rtl, tlm, _ = generate_mechanism_pair(mechs, seed=s)
        tests.append({"name": f"test_{i:04d}", "rtl": rtl, "tlm": apply_timing_jitter(tlm, jitter_ns, s), "truth": truth_label(mechs)})
    return tests


def ari(truth: List[str], pred: List[str]) -> float:
    n = len(truth)
    if n < 2:
        return 1.0
    pairs = Counter(zip(truth, pred))
    a, b = Counter(truth), Counter(pred)
    index = sum(comb(v, 2) for v in pairs.values())
    sa, sb = sum(comb(v, 2) for v in a.values()), sum(comb(v, 2) for v in b.values())
    expected = sa * sb / comb(n, 2)
    max_index = (sa + sb) / 2
    return 1.0 if max_index == expected else (index - expected) / (max_index - expected)


def score(truth: List[str], pred: List[str], agent_runs: int) -> Dict[str, Any]:
    n = len(truth)
    # unconfirmed tests are their own singletons for ARI: nobody grouped them
    pred_ari = [p if p != UNCONFIRMED else f"{UNCONFIRMED}#{i}" for i, p in enumerate(pred)]
    return {
        "tests": n,
        "label_accuracy": sum(t == p for t, p in zip(truth, pred)) / n,
        "wrong_confirmed": sum(p not in (t, UNCONFIRMED) for t, p in zip(truth, pred)) / n,
        "unconfirmed": sum(p == UNCONFIRMED for p in pred) / n,
        "ari": ari(truth, pred_ari),
        "clusters": len(set(p for p in pred if p != UNCONFIRMED)),
        "agent_runs_per_test": agent_runs / n,
    }


async def evaluate(tests, provider_factory, max_agent_runs: int) -> Dict[str, Dict[str, Any]]:
    store = ScenarioStore(max_items=100_000)
    ids = [store.add(t["rtl"], t["tlm"], name=t["name"]).scenario_id for t in tests]
    truth = [t["truth"] for t in tests]

    fd = []
    for sid in ids:
        top = fd_rule_report(store, sid)["hypotheses"][0]
        has_findings = bool(store.get(sid).result.findings)
        fd.append(CLEAN if not has_findings else (UNCONFIRMED if top["mechanism"] == "OTHER" else top["mechanism"]))

    sup = await run_batch(ids, provider_factory, store=store, max_agent_runs=max_agent_runs)
    sup_map = sup.assignments()

    every = []
    every_runs = 0
    for sid in ids:
        r = await run_batch([sid], provider_factory, store=store, max_agent_runs=1)
        every_runs += r.agent_runs
        every.append(r.assignments()[sid])

    return {
        "first-divergence": score(truth, fd, 0),
        "triage-every-test": score(truth, every, every_runs),
        "supervisor": score(truth, [sup_map[s] for s in ids], sup.agent_runs),
    }


def to_markdown(results: Dict[int, Dict[str, Dict[str, Any]]], config: Dict[str, Any]) -> str:
    lines = [
        "# TraceLens batch clustering benchmark",
        "",
        f"Synthetic regression run of {config['tests']} tests ({config['provider']}), bug mix skewed like a real run "
        "(a few bugs hit many tests, 10% clean). Generated by `python -m evals.batch_eval`.",
    ]
    metrics = [
        ("Label accuracy", "label_accuracy", True),
        ("Wrong confirmed", "wrong_confirmed", True),
        ("Unconfirmed (to a human)", "unconfirmed", True),
        ("ARI vs ground truth", "ari", False),
        ("Clusters found", "clusters", False),
        ("Agent runs per test", "agent_runs_per_test", False),
    ]
    for j, res in results.items():
        methods = list(res)
        lines += [
            "",
            f"## {'Exact timestamps' if j == 0 else f'TLM timing jitter 0-{j} ns'}",
            "",
            "| Metric | " + " | ".join(methods) + " |",
            "|---|" + "---|" * len(methods),
        ]
        for title, key, pct in metrics:
            cells = []
            for m in methods:
                v = res[m][key]
                cells.append(f"{v * 100:.1f}%" if pct else (f"{v:.2f}" if isinstance(v, float) else str(v)))
            lines.append(f"| {title} | " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--provider", choices=["openai", "anthropic"], help="use an LLM agent instead of the rule policy")
    p.add_argument("--model")
    p.add_argument("--tests", type=int, default=60)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--jitter", default="0,150")
    p.add_argument("--max-agent-runs", type=int, default=40)
    p.add_argument("--out", type=Path)
    a = p.parse_args()

    factory = (lambda: make_provider(a.provider, a.model)) if a.provider else RulePolicyProvider
    results: Dict[int, Dict[str, Dict[str, Any]]] = {}
    for j in [int(x) for x in a.jitter.split(",") if x.strip()]:
        tests = build_run(a.tests, j, a.seed)
        results[j] = anyio.run(evaluate, tests, factory, a.max_agent_runs)

    config = {"tests": a.tests, "seed": a.seed, "provider": a.provider or "rule-policy", "model": a.model}
    md = to_markdown(results, config)
    print(md)
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        stem = f"batch_{a.provider}" if a.provider else "batch_references"
        (a.out / f"{stem}.md").write_text(md)
        (a.out / f"{stem}.json").write_text(json.dumps({"config": config, "results": {str(k): v for k, v in results.items()}}, indent=2))


if __name__ == "__main__":
    main()
