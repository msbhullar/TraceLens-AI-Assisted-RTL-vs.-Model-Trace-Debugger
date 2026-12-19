"""
A deterministic, rule-based stand-in for an LLM.

It drives the real Investigator loop and real MCP tools without any API
call: read the first divergence, run every check, submit the passing ones
as hypotheses. CI uses it to test the whole agent pipeline end to end, and
the agent eval reports it as the "run every check" reference. It is not a
language model and its results are never presented as agent results.
"""

import json
from typing import Any, Dict, List

from agents.llm import AssistantTurn, ToolCall, ToolSpec

CHECK_TO_MECHANISM = {
    "constant_time_shift": "CONSTANT_TIME_SHIFT",
    "byte_swap": "BYTE_SWAP",
    "stale_register": "STALE_REGISTER",
    "state_skip": "STATE_SKIP",
    "missing_after_annotation": "DROPPED_RESPONSE",
}


class RulePolicyProvider:
    name = "rule-policy"

    def __init__(self, model: str = "run-every-check"):
        self.model = model

    def complete(self, system: str, transcript: List[Dict[str, Any]], tools: List[ToolSpec]) -> AssistantTurn:
        sid = transcript[0]["content"].split("scenario ")[1].split(".")[0]
        tool_results = [m for m in transcript if m["role"] == "tool"]
        if not tool_results:
            return AssistantTurn(tool_calls=[ToolCall("c0", "get_first_divergence", {"scenario_id": sid})])
        if len(tool_results) == 1:
            return AssistantTurn(
                tool_calls=[
                    ToolCall(f"c{i + 1}", "run_check", {"scenario_id": sid, "check": name})
                    for i, name in enumerate(CHECK_TO_MECHANISM)
                ]
            )
        return AssistantTurn(tool_calls=[ToolCall("submit", "submit_report", self._report(tool_results))])

    @staticmethod
    def _report(tool_results: List[Dict[str, Any]]) -> Dict[str, Any]:
        fd = json.loads(tool_results[0]["content"])
        hyps = []
        for m in tool_results[1:]:
            if m["is_error"]:
                continue
            r = json.loads(m["content"])
            if not r.get("passed"):
                continue
            evidence = []
            for ev in r["evidence"][:3]:
                for side in ("rtl", "tlm"):
                    if side in ev:
                        evidence.append(
                            {"source": side.upper(), "line_no": ev[side]["line_no"], "txn_id": ev[side]["txn_id"]}
                        )
            hyps.append(
                {
                    "rank": len(hyps) + 1,
                    "cause": r["summary"],
                    "mechanism": CHECK_TO_MECHANISM[r["check"]],
                    "root_txn_id": r["explains"][0] if r["explains"] else None,
                    "check": r["check"],
                    "check_passed": True,
                    "evidence": evidence,
                    "confidence": 0.9,
                }
            )
        # Earliest cause first: order by the first RTL line each hypothesis cites.
        def first_line(h: Dict[str, Any]) -> int:
            lines = [e["line_no"] for e in h["evidence"] if e["source"] == "RTL"]
            return min(lines) if lines else 10**9

        hyps.sort(key=first_line)
        for i, h in enumerate(hyps):
            h["rank"] = i + 1
        if not hyps:
            first = fd.get("first_divergence") or {}
            hyps = [
                {
                    "rank": 1,
                    "cause": f"Unexplained divergence: {first.get('description', 'no findings')}",
                    "mechanism": "OTHER",
                    "root_txn_id": (first.get("txn_ids") or [None])[0],
                    "confidence": 0.2,
                }
            ]
        return {"summary": "Rule-based reference: every check run, passing ones reported.", "hypotheses": hyps[:3]}
