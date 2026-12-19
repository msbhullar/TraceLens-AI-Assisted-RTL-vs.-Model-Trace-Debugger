"""
Run a verified triage from the command line: Investigator -> Verifier
(-> one retry with feedback) -> Markdown report.

    cd backend
    python -m agents --demo STATE_SKIP --provider openai
    python -m agents --demo CONSTANT_TIME_SHIFT BYTE_SWAP --provider anthropic --model claude-opus-5-5
    python -m agents --rtl run.rtl.log --tlm run.tlm.log --provider openai
    python -m agents --demo STATE_SKIP --provider rule-policy      # no API key, scripted reference

Prints the Markdown report; --json prints the whole session instead.
--no-verify runs the Investigator alone.
"""

import argparse
import json
from pathlib import Path

import anyio

from agents.investigator import DEFAULT_MAX_TOOL_CALLS
from agents.llm import make_provider
from agents.policy import RulePolicyProvider
from agents.report import render_markdown
from agents.triage import run_triage
from app.parser.mechanism_generator import BugMechanism, generate_mechanism_pair
from app.store import ScenarioStore


def main() -> None:
    p = argparse.ArgumentParser(description="TraceLens Investigator agent")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--demo", nargs="*", metavar="MECHANISM", help=f"any of {[m.value for m in BugMechanism]}")
    src.add_argument("--rtl", type=Path, help="RTL log file (use with --tlm)")
    p.add_argument("--tlm", type=Path)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--provider", default="openai", choices=["openai", "anthropic", "rule-policy"])
    p.add_argument("--model")
    p.add_argument("--max-tool-calls", type=int, default=DEFAULT_MAX_TOOL_CALLS)
    p.add_argument("--no-verify", action="store_true", help="skip the Verifier and retry")
    p.add_argument("--json", action="store_true", help="print the session as JSON")
    a = p.parse_args()

    store = ScenarioStore()
    truth = None
    if a.rtl:
        if not a.tlm:
            p.error("--rtl needs --tlm")
        sc = store.add(a.rtl.read_text(), a.tlm.read_text(), name=a.rtl.stem)
    else:
        rtl, tlm, labels = generate_mechanism_pair([BugMechanism(m.upper()) for m in a.demo], seed=a.seed)
        sc = store.add(rtl, tlm, name="demo")
        truth = [{"mechanism": l.mechanism.value, "root_txn_id": l.root_txn_id} for l in labels]

    provider = RulePolicyProvider() if a.provider == "rule-policy" else make_provider(a.provider, a.model)
    session = anyio.run(
        lambda: run_triage(
            sc.scenario_id, provider, store=store, max_tool_calls=a.max_tool_calls, verify=not a.no_verify
        )
    )
    out = session.to_dict()
    if a.json:
        if truth is not None:
            out["ground_truth"] = truth
        print(json.dumps(out, indent=2, default=str))
        return
    print(render_markdown(sc, out))
    if truth is not None:
        print("\n---\nGround truth (demo only): " + ", ".join(f"{t['mechanism']} @ {t['root_txn_id']}" for t in truth))


if __name__ == "__main__":
    main()
