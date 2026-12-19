"""
Investigator agent benchmark.

Runs the Investigator on labelled bug-mechanism scenarios and scores its
report against ground truth. Two references need no LLM and are always
reported next to the agent:

  first-divergence rule  - guess the mechanism from the earliest finding alone
  rule-policy            - the agent loop driven by a script that runs every
                           check (an upper reference on this synthetic set)

Metrics
  top-1 mechanism   rank-1 hypothesis names a true mechanism (both, for two-bug cases, in top 2)
  top-3 mechanism   every true mechanism appears in the top 3
  root txn          rank-1 hypothesis names the true root transaction
  confidently wrong rank-1 is wrong with confidence >= 0.7
  clean false alarm on clean traces, rank-1 is not OTHER with confidence >= 0.5
  citation validity share of cited (log, line, txn) triples that exist
  report rate       runs that ended with a valid submit_report

Verifier ablation ("+verifier" columns): the same method with the Verifier
behind it (and, for agents, one retry with the verifier's feedback).
  top-1 verified    rank-1 is correct and passed its deterministic check
  wrong but verified rank-1 names a mechanism that is not there, yet passed a check
  sent to human     rank-1 failed or has no check, so it is shown as unconfirmed

Usage (from backend/):
    python -m evals.agent_eval                                   # references only, no API key
    python -m evals.agent_eval --provider openai --model gpt-4o-mini
    python -m evals.agent_eval --provider anthropic --model claude-opus-5-5 --out evals/results
LLM runs make paid API calls: about (scenarios x profiles) agent runs.
"""

import argparse
import itertools
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import anyio

from agents.investigator import investigate
from agents.llm import make_provider
from agents.policy import RulePolicyProvider
from agents.triage import run_triage
from agents.verifier import verify_report
from app.parser.mechanism_generator import BugMechanism, generate_mechanism_pair
from app.store import ScenarioStore
from mcp_server import build_server

from evals.dataset import apply_timing_jitter
from evals.mechanism_eval import _EXCLUDED_PAIRS

FD_RULE = {
    "TIMING_MISMATCH": "CONSTANT_TIME_SHIFT",
    "STATE_MISMATCH": "STATE_SKIP",
    "MISSING_TRANSACTION": "DROPPED_RESPONSE",
}


def build_cases(seeds: int, two_bug_seeds: int, clean: int, jitter_ns: int) -> List[Dict[str, Any]]:
    cases = []
    base = 9000
    combos = [
        c for c in itertools.combinations(list(BugMechanism), 2) if frozenset(c) not in _EXCLUDED_PAIRS
    ]
    plan = [([m], seeds) for m in BugMechanism] + [(list(c), two_bug_seeds) for c in combos] + [([], clean)]
    for mechs, n in plan:
        for i in range(n):
            rtl, tlm, labels = generate_mechanism_pair(mechs, seed=base + i)
            cases.append(
                {
                    "group": "+".join(m.value for m in mechs) if len(mechs) == 1 else ("TWO_BUGS" if mechs else "CLEAN"),
                    "rtl": rtl,
                    "tlm": apply_timing_jitter(tlm, jitter_ns, base + i),
                    "labels": [(l.mechanism.value, l.root_txn_id) for l in labels],
                }
            )
    return cases


def fd_rule_report(store: ScenarioStore, sid: str) -> Dict[str, Any]:
    """Baseline: mechanism guessed from the first divergence only."""
    res = store.get(sid).result
    fd = res.localization.first_divergence
    if fd is None:
        return {"hypotheses": [{"rank": 1, "mechanism": "OTHER", "confidence": 0.9, "root_txn_id": None}]}
    t = fd.finding.mismatch_type
    t = t.value if hasattr(t, "value") else str(t)
    mech = FD_RULE.get(t, "OTHER")
    if t == "DATA_MISMATCH":
        txn = fd.finding.txn_ids[0]
        etype = next((e.event_type for e in res.rtl_events if e.txn_id == txn), "")
        mech = "STALE_REGISTER" if etype == "REG_READ" else "BYTE_SWAP"
    return {"hypotheses": [{"rank": 1, "mechanism": mech, "confidence": 0.7, "root_txn_id": fd.finding.txn_ids[0]}]}


def score(case: Dict[str, Any], report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    truth = {m for m, _ in case["labels"]}
    roots = [r for _, r in case["labels"]]
    hyps = sorted((report or {}).get("hypotheses", []), key=lambda h: h.get("rank", 99))
    top = hyps[0] if hyps else None
    mechs = [h.get("mechanism") for h in hyps]
    s: Dict[str, Any] = {"group": case["group"], "reported": report is not None}
    verified = None
    if top and "verification" in top:
        verified = top["verification"].get("verified") is True
        s["sent_to_human"] = not verified
    if not truth:  # clean
        s["false_alarm"] = bool(top and top.get("mechanism") != "OTHER" and top.get("confidence", 0) >= 0.5)
        if verified is not None:
            s["false_alarm"] = s["false_alarm"] and verified
        return s
    k = len(truth)
    s["top1"] = bool(hyps) and truth <= set(mechs[:k]) if k > 1 else bool(top and top.get("mechanism") in truth)
    s["top3"] = truth <= set(mechs[:3])
    s["root"] = bool(top and top.get("root_txn_id") == roots[0])
    s["confidently_wrong"] = bool(top and not s["top1"] and top.get("confidence", 0) >= 0.7)
    if verified is not None:
        s["top1_verified"] = s["top1"] and verified
        s["wrong_verified"] = bool(top.get("mechanism") not in truth) and verified
        # an unverified rank-1 is shown as unconfirmed, so it is not "confident"
        s["confidently_wrong"] = s["wrong_verified"]
    return s


async def run_profile(
    method: str,
    provider_name: Optional[str],
    model: Optional[str],
    cases,
    concurrency: int,
    max_tool_calls: int,
    verify: bool = False,
) -> Dict[str, Any]:
    store = ScenarioStore(max_items=100_000)
    server = build_server(store)
    rows: List[Dict[str, Any]] = []
    limiter = anyio.CapacityLimiter(concurrency)

    async def one(case):
        sid = store.add(case["rtl"], case["tlm"]).scenario_id
        if method == "fd-rule":
            report = fd_rule_report(store, sid)
            if verify:
                report = {"hypotheses": verify_report(store.get(sid), report)["hypotheses"]}
            rows.append({**score(case, report), "citations": None})
            return
        provider = RulePolicyProvider() if method == "rule-policy" else make_provider(provider_name, model)
        async with limiter:
            if verify:
                sess = await run_triage(sid, provider, store=store, server=server, max_tool_calls=max_tool_calls)
                report, citations, calls = sess.report, sess.citations, sess.tool_calls
                tokens, seconds, stopped = sess.input_tokens + sess.output_tokens, sess.seconds, sess.stopped_reason
                error = next((r["error"] for r in sess.rounds_log if r.get("error")), None)
                rounds = sess.rounds
            else:
                res = await investigate(sid, provider, store=store, server=server, max_tool_calls=max_tool_calls)
                report, citations, calls = res.report, res.citations, len(res.tool_calls)
                tokens, seconds, stopped, error = res.input_tokens + res.output_tokens, res.seconds, res.stopped_reason, res.error
                rounds = 1
        row = score(case, report)
        row.update(
            citations=citations or None,
            tool_calls=calls,
            tokens=tokens,
            seconds=seconds,
            stopped=stopped,
            error=error,
            rounds=rounds,
        )
        rows.append(row)

    async with anyio.create_task_group() as tg:
        for case in cases:
            tg.start_soon(one, case)
    return aggregate(rows)


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def aggregate(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    buggy = [r for r in rows if "top1" in r]
    clean = [r for r in rows if "false_alarm" in r]
    cites = [r["citations"] for r in rows if r.get("citations")]
    total_c = sum(c["total"] for c in cites)
    by_group: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in buggy:
        by_group[r["group"]].append(r)
    return {
        "scenarios": len(rows),
        "report_rate": _mean([r["reported"] for r in rows]),
        "top1": _mean([r["top1"] for r in buggy]),
        "top3": _mean([r["top3"] for r in buggy]),
        "root_txn": _mean([r["root"] for r in buggy]),
        "confidently_wrong": _mean([r["confidently_wrong"] for r in buggy]),
        "clean_false_alarm": _mean([r["false_alarm"] for r in clean]),
        "top1_verified": _mean([r.get("top1_verified") for r in buggy]),
        "wrong_verified": _mean([r.get("wrong_verified") for r in buggy]),
        "sent_to_human": _mean([r.get("sent_to_human") for r in rows]),
        "mean_rounds": _mean([r.get("rounds") for r in rows]),
        "citation_validity": (sum(c["valid"] for c in cites) / total_c) if total_c else None,
        "mean_tool_calls": _mean([r.get("tool_calls") for r in rows]),
        "mean_tokens": _mean([r.get("tokens") for r in rows]),
        "mean_seconds": _mean([r.get("seconds") for r in rows]),
        "errors": [r["error"] for r in rows if r.get("error")][:5],
        "top1_by_group": {g: _mean([r["top1"] for r in rs]) for g, rs in sorted(by_group.items())},
    }


def _fmt(v, pct=True):
    if v is None:
        return "n/a"
    return f"{v * 100:.1f}%" if pct else f"{v:.1f}"


def to_markdown(results: Dict[str, Dict[int, Dict[str, Any]]], config: Dict[str, Any]) -> str:
    methods = list(results)
    lines = [
        "# TraceLens Investigator agent benchmark",
        "",
        f"{config['scenarios']} scenarios per profile ({config['seeds']} per mechanism, {config['two_bug_seeds']} per "
        f"two-bug combination, {config['clean']} clean), max {config['max_tool_calls']} tool calls per run. "
        "Generated by `python -m evals.agent_eval`.",
        "",
        "`fd-rule` guesses the mechanism from the first divergence alone. `rule-policy` drives the agent loop with a "
        "script that runs every check; it is a reference, not a language model. `+verifier` puts the deterministic "
        "Verifier behind the method: unverified answers are shown as unconfirmed and sent to a human, and agents get "
        "one retry with the verifier's feedback. With the verifier, \"confidently wrong\" means wrong but verified.",
    ]
    metrics = [
        ("Top-1 mechanism", "top1", True),
        ("Top-3 mechanism", "top3", True),
        ("Root transaction", "root_txn", True),
        ("Confidently wrong", "confidently_wrong", True),
        ("Clean false alarm", "clean_false_alarm", True),
        ("Top-1 verified", "top1_verified", True),
        ("Sent to human", "sent_to_human", True),
        ("Citation validity", "citation_validity", True),
        ("Report rate", "report_rate", True),
        ("Mean rounds", "mean_rounds", False),
        ("Mean tool calls", "mean_tool_calls", False),
        ("Mean tokens", "mean_tokens", False),
        ("Mean seconds", "mean_seconds", False),
    ]
    for j in config["jitters"]:
        lines += [
            "",
            f"## {'Exact timestamps' if j == 0 else f'TLM timing jitter 0-{j} ns'}",
            "",
            "| Metric | " + " | ".join(methods) + " |",
            "|---|" + "---|" * len(methods),
        ]
        for title, key, pct in metrics:
            lines.append(f"| {title} | " + " | ".join(_fmt(results[m][j][key], pct) for m in methods) + " |")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--provider", choices=["openai", "anthropic"], help="also run the LLM agent")
    p.add_argument("--model")
    p.add_argument("--seeds", type=int, default=4)
    p.add_argument("--two-bug-seeds", type=int, default=1)
    p.add_argument("--clean", type=int, default=4)
    p.add_argument("--jitter", default="0,150")
    p.add_argument("--max-tool-calls", type=int, default=8)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--out", type=Path)
    a = p.parse_args()

    jitters = [int(j) for j in a.jitter.split(",") if j.strip()]
    methods = ["fd-rule", "fd-rule+verifier", "rule-policy"]
    if a.provider:
        methods += [f"agent:{a.provider}", f"agent:{a.provider}+verifier"]
    results: Dict[str, Dict[int, Dict[str, Any]]] = {m: {} for m in methods}
    n = 0
    for j in jitters:
        cases = build_cases(a.seeds, a.two_bug_seeds, a.clean, j)
        n = len(cases)
        for m in methods:
            base, verify = m.split("+")[0], m.endswith("+verifier")
            method = "llm" if base.startswith("agent:") else base
            results[m][j] = anyio.run(
                run_profile, method, a.provider, a.model, cases, a.concurrency, a.max_tool_calls, verify
            )

    config = {
        "scenarios": n,
        "seeds": a.seeds,
        "two_bug_seeds": a.two_bug_seeds,
        "clean": a.clean,
        "jitters": jitters,
        "max_tool_calls": a.max_tool_calls,
        "provider": a.provider,
        "model": a.model,
    }
    md = to_markdown(results, config)
    print(md)
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        stem = f"agent_{a.provider}" if a.provider else "agent_references"
        (a.out / f"{stem}.md").write_text(md)
        (a.out / f"{stem}.json").write_text(
            json.dumps({"config": config, "results": {m: {str(j): r for j, r in v.items()} for m, v in results.items()}}, indent=2)
        )


if __name__ == "__main__":
    main()
