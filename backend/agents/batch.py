"""
Batch mode: group a whole regression run by root cause.

A regression run can fail in hundreds of tests that share a handful of real
bugs. Running the agent on every test would be slow and costly, so the
Supervisor does this:

  1. Pre-group in code by fingerprint: the set of mismatch types a test shows
     (tests with no findings go straight to CLEAN).
  2. Triage one representative per group with the full Investigator ->
     Verifier flow.
  3. For every other member, re-run the representative's *verified* checks
     on that member (deterministic, no LLM). The member joins the
     representative's cluster only if they all pass, explain about as much
     as on the representative, and exactly the same set of library checks
     passes on both (so a test with an extra bug is not folded in).
  4. Members that don't confirm become new representatives and are triaged
     themselves, up to `max_agent_runs`; the rest are left as unconfirmed.

Clusters are keyed by the set of verified mechanisms. Inside a cluster the
check details (register, skipped state, delay, ...) are listed as variants,
so an engineer can see whether it is one bug site or several.
"""

import time
import uuid
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import anyio

from agents.investigator import DEFAULT_MAX_TOOL_CALLS
from agents.llm import LLMProvider
from agents.triage import TriageSession, TriageStore, run_triage
from agents.verifier import verify_report
from app.store import Scenario, ScenarioStore, default_store
from app.tools.checks import CHECKS, run_check
from mcp_server import build_server

UNCONFIRMED = "UNCONFIRMED"
CLEAN = "CLEAN"
COVERAGE_SLACK = 0.25  # a member may explain up to 25 points less of its findings than the representative

# Which check detail identifies "where" a bug is, per mechanism.
VARIANT_KEYS = {
    "CONSTANT_TIME_SHIFT": "delta_ns",
    "BYTE_SWAP": "addrs",
    "STALE_REGISTER": "addrs",
    "STATE_SKIP": "skipped_states",
    "DROPPED_RESPONSE": "annotation",
}


def fingerprint(scenario: Scenario) -> Tuple[str, ...]:
    types = {f.mismatch_type.value if hasattr(f.mismatch_type, "value") else str(f.mismatch_type)
             for f in scenario.result.findings}
    return tuple(sorted(types))


def check_signature(scenario: Scenario) -> frozenset:
    """The set of deterministic checks that pass with default arguments (cheap, no LLM)."""
    return frozenset(name for name in CHECKS if run_check(scenario, name).get("passed"))


def _coverage(verification: Dict[str, Any]) -> float:
    total = verification["findings_total"]
    return verification["findings_explained"] / total if total else 1.0


def _verified(hyps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [h for h in hyps if (h.get("verification") or {}).get("verified")]


def _variant(h: Dict[str, Any]) -> str:
    key = VARIANT_KEYS.get(h["mechanism"])
    value = (h.get("verification") or {}).get("details", {}).get(key)
    if isinstance(value, list):
        value = ",".join(str(v) for v in value if v is not None) or "packet data"
    return f"{key}={value}" if key and value is not None else ""


@dataclass
class Member:
    scenario_id: str
    name: Optional[str]
    how: str  # triaged | confirmed | clean | unconfirmed
    root_txn_ids: List[str] = field(default_factory=list)
    variants: List[str] = field(default_factory=list)
    triage_id: Optional[str] = None
    coverage: Optional[float] = None


@dataclass
class Cluster:
    cluster_id: str
    label: str
    mechanisms: List[str]
    members: List[Member] = field(default_factory=list)
    representative_triage_ids: List[str] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.members)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["size"] = self.size
        d["variants"] = dict(Counter(v for m in self.members for v in m.variants).most_common())
        return d


@dataclass
class BatchResult:
    batch_id: str
    provider: str
    model: str
    scenarios: int
    agent_runs: int
    confirmed_in_code: int
    clusters: List[Cluster]
    seconds: float
    input_tokens: int = 0
    output_tokens: int = 0

    def assignments(self) -> Dict[str, str]:
        return {m.scenario_id: c.label for c in self.clusters for m in c.members}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "provider": self.provider,
            "model": self.model,
            "scenarios": self.scenarios,
            "agent_runs": self.agent_runs,
            "confirmed_in_code": self.confirmed_in_code,
            "seconds": self.seconds,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "clusters": [c.to_dict() for c in self.clusters],
        }


async def run_batch(
    scenario_ids: List[str],
    make_provider: Callable[[], LLMProvider],
    store: Optional[ScenarioStore] = None,
    triage_store: Optional[TriageStore] = None,
    max_agent_runs: int = 20,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    concurrency: int = 4,
) -> BatchResult:
    """
    Cluster `scenario_ids` (already in `store`) by verified root cause.
    `make_provider` builds one provider per agent run.
    """
    store = store or default_store
    server = build_server(store)
    t0 = time.perf_counter()
    scenarios = {sid: store.get(sid) for sid in scenario_ids}

    groups: "OrderedDict[Tuple[str, ...], List[str]]" = OrderedDict()
    clean: List[str] = []
    for sid, sc in scenarios.items():
        fp = fingerprint(sc)
        (clean if not fp else groups.setdefault(fp, [])).append(sid)

    clusters: Dict[str, Cluster] = {}
    unconfirmed: List[Member] = []
    agent_runs = 0
    confirmed = 0
    tokens = [0, 0]
    provider_name, model_name = "", ""
    limiter = anyio.CapacityLimiter(concurrency)

    def cluster_for(mechanisms: List[str]) -> Cluster:
        label = "+".join(sorted(mechanisms)) if mechanisms else UNCONFIRMED
        if label not in clusters:
            clusters[label] = Cluster(f"c{len(clusters) + 1}", label, sorted(mechanisms))
        return clusters[label]

    async def triage(sid: str) -> TriageSession:
        nonlocal agent_runs, provider_name, model_name
        agent_runs += 1
        async with limiter:
            sess = await run_triage(sid, make_provider(), store=store, server=server, max_tool_calls=max_tool_calls)
        provider_name, model_name = sess.provider, sess.model
        tokens[0] += sess.input_tokens
        tokens[1] += sess.output_tokens
        if triage_store is not None:
            triage_store.add(sess)
        return sess

    async def resolve_group(members: List[str]) -> None:
        nonlocal confirmed
        pending = list(members)
        while pending:
            if agent_runs >= max_agent_runs:
                unconfirmed.extend(Member(s, scenarios[s].name, "unconfirmed") for s in pending)
                return
            rep_id = pending.pop(0)
            sess = await triage(rep_id)
            hyps = (sess.report or {}).get("hypotheses", [])
            verified = _verified(hyps)
            mechs = [h["mechanism"] for h in verified]
            cluster = cluster_for(mechs)
            rep_cov = sess.findings_explained / max(1, len(scenarios[rep_id].result.findings))
            cluster.members.append(
                Member(
                    rep_id,
                    scenarios[rep_id].name,
                    "triaged",
                    [h.get("root_txn_id") for h in verified if h.get("root_txn_id")],
                    [v for v in map(_variant, verified) if v],
                    sess.triage_id,
                    round(rep_cov, 3),
                )
            )
            cluster.representative_triage_ids.append(sess.triage_id)
            if not verified:
                continue  # nothing to confirm others with; each one gets its own triage
            # default check arguments: the representative's may name its own transactions
            replay = [{"mechanism": h["mechanism"], "rank": i + 1, "cause": "", "confidence": 1} for i, h in enumerate(verified)]
            rep_sig = check_signature(scenarios[rep_id])
            rest = []
            for sid in pending:
                v = verify_report(scenarios[sid], {"hypotheses": replay})
                ok = all(h["verification"]["verified"] for h in v["hypotheses"])
                cov = _coverage(v)
                if ok and cov >= rep_cov - COVERAGE_SLACK and check_signature(scenarios[sid]) == rep_sig:
                    confirmed += 1
                    cluster.members.append(
                        Member(
                            sid,
                            scenarios[sid].name,
                            "confirmed",
                            [h.get("root_txn_id") for h in v["hypotheses"] if h.get("root_txn_id")],
                            [x for x in map(_variant, v["hypotheses"]) if x],
                            None,
                            round(cov, 3),
                        )
                    )
                else:
                    rest.append(sid)
            pending = rest

    async with anyio.create_task_group() as tg:
        for members in groups.values():
            tg.start_soon(resolve_group, members)

    ordered = sorted(clusters.values(), key=lambda c: (c.label == UNCONFIRMED, -c.size))
    if unconfirmed:
        cluster_for([]).members.extend(unconfirmed)
        ordered = sorted(clusters.values(), key=lambda c: (c.label == UNCONFIRMED, -c.size))
    if clean:
        ordered.append(Cluster(f"c{len(clusters) + 1}", CLEAN, [], [Member(s, scenarios[s].name, "clean") for s in clean]))
    for i, c in enumerate(ordered, start=1):
        c.cluster_id = f"c{i}"

    return BatchResult(
        batch_id=f"b_{uuid.uuid4().hex[:8]}",
        provider=provider_name,
        model=model_name,
        scenarios=len(scenario_ids),
        agent_runs=agent_runs,
        confirmed_in_code=confirmed,
        clusters=ordered,
        seconds=round(time.perf_counter() - t0, 2),
        input_tokens=tokens[0],
        output_tokens=tokens[1],
    )


def render_markdown(batch: BatchResult) -> str:
    lines = [
        f"# TraceLens regression triage: {batch.scenarios} tests",
        "",
        f"- **Clusters:** {sum(1 for c in batch.clusters if c.label not in (CLEAN, UNCONFIRMED))} root causes, "
        f"plus {sum(c.size for c in batch.clusters if c.label == CLEAN)} clean and "
        f"{sum(c.size for c in batch.clusters if c.label == UNCONFIRMED)} unconfirmed tests",
        f"- **Agent runs:** {batch.agent_runs} ({batch.provider or 'none'} / {batch.model or '-'}); "
        f"{batch.confirmed_in_code} tests confirmed by re-running verified checks in code",
        "",
        "| Cluster | Root cause | Tests | Variants | Example |",
        "|---|---|---|---|---|",
    ]
    for c in batch.clusters:
        variants = ", ".join(f"{k} x{n}" for k, n in c.to_dict()["variants"].items()) or "-"
        ex = c.members[0]
        roots = f" @ {', '.join(ex.root_txn_ids)}" if ex.root_txn_ids else ""
        lines.append(f"| {c.cluster_id} | {c.label} | {c.size} | {variants} | `{ex.name or ex.scenario_id}`{roots} |")
    lines.append("")
    return "\n".join(lines)


class BatchStore:
    def __init__(self) -> None:
        self._items: Dict[str, BatchResult] = {}

    def add(self, batch: BatchResult) -> BatchResult:
        self._items[batch.batch_id] = batch
        return batch

    def get(self, batch_id: str) -> BatchResult:
        return self._items[batch_id]


default_batch_store = BatchStore()


def _main() -> None:
    """
    python -m agents.batch --dir regress/ --provider openai       # *.rtl.log + *.tlm.log pairs
    python -m agents.batch --demo 40 --jitter 150                  # synthetic regression, rule policy
    """
    import argparse
    import json
    from pathlib import Path

    from agents.llm import make_provider
    from agents.policy import RulePolicyProvider

    p = argparse.ArgumentParser(description="Cluster a regression run by verified root cause")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--dir", type=Path, help="folder with <test>.rtl.log and <test>.tlm.log files")
    src.add_argument("--demo", type=int, metavar="N", help="synthetic regression of N tests")
    p.add_argument("--jitter", type=int, default=0, help="TLM timing jitter for --demo (ns)")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--provider", default="rule-policy", choices=["openai", "anthropic", "rule-policy"])
    p.add_argument("--model")
    p.add_argument("--max-agent-runs", type=int, default=20)
    p.add_argument("--json", action="store_true")
    a = p.parse_args()

    store = ScenarioStore(max_items=100_000)
    ids: List[str] = []
    if a.dir:
        for rtl in sorted(a.dir.glob("*.rtl.log")):
            tlm = rtl.with_name(rtl.name.replace(".rtl.log", ".tlm.log"))
            if not tlm.exists():
                print(f"skip {rtl.name}: no {tlm.name}")
                continue
            ids.append(store.add(rtl.read_text(), tlm.read_text(), name=rtl.name[: -len(".rtl.log")]).scenario_id)
        if not ids:
            p.error(f"no *.rtl.log / *.tlm.log pairs in {a.dir}")
    else:
        from evals.batch_eval import build_run

        for t in build_run(a.demo, a.jitter, a.seed):
            ids.append(store.add(t["rtl"], t["tlm"], name=f"{t['name']} [{t['truth']}]").scenario_id)

    factory = RulePolicyProvider if a.provider == "rule-policy" else (lambda: make_provider(a.provider, a.model))
    result = anyio.run(lambda: run_batch(ids, factory, store=store, max_agent_runs=a.max_agent_runs))
    print(json.dumps(result.to_dict(), indent=2, default=str) if a.json else render_markdown(result))


if __name__ == "__main__":
    _main()
