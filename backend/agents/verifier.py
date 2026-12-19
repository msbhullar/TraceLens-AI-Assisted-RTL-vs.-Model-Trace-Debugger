"""
The Verifier: tests every hypothesis in code.

No LLM is involved. For each hypothesis the verifier runs the deterministic
check that matches its mechanism (with the agent's arguments when they
work), then checks that the claimed root transaction is one the check
actually explains. Verified hypotheses move to the top; a report with no
verified hypothesis goes back to the Investigator with the evidence.
"""

from typing import Any, Dict, List

from app.store import Scenario
from app.tools.checks import run_check

MECHANISM_TO_CHECK = {
    "CONSTANT_TIME_SHIFT": "constant_time_shift",
    "BYTE_SWAP": "byte_swap",
    "STALE_REGISTER": "stale_register",
    "STATE_SKIP": "state_skip",
    "DROPPED_RESPONSE": "missing_after_annotation",
}


def _rtl_time(scenario: Scenario) -> Dict[str, int]:
    return {e.txn_id: e.timestamp_ns for e in scenario.result.rtl_events}


def verify_hypothesis(scenario: Scenario, hyp: Dict[str, Any]) -> Dict[str, Any]:
    mech = hyp.get("mechanism")
    check = MECHANISM_TO_CHECK.get(mech)
    out: Dict[str, Any] = {
        "rank": hyp.get("rank"),
        "mechanism": mech,
        "check": check,
        "verified": None,
        "root_ok": None,
        "suggested_root_txn_id": None,
        "explains": 0,
        "summary": "",
    }
    if check is None:
        out["summary"] = "No deterministic check exists for this mechanism; needs a human."
        return out
    if hyp.get("check") and hyp["check"] != check:
        out["note"] = f"Agent named check {hyp['check']!r}; verifier used {check!r} for {mech}."

    result = run_check(scenario, check, **(hyp.get("check_args") or {}))
    if "error" in result:  # bad arguments from the agent: retry with defaults
        result = run_check(scenario, check)
    out["verified"] = bool(result.get("passed"))
    out["summary"] = result.get("summary", "")
    out["details"] = result.get("details", {})
    out["evidence"] = result.get("evidence", [])[:3]
    explains: List[str] = result.get("explains", [])
    out["explains"] = len(explains)

    if out["verified"] and explains:
        times = _rtl_time(scenario)
        earliest = min(explains, key=lambda t: times.get(t, float("inf")))
        out["suggested_root_txn_id"] = earliest
        root = hyp.get("root_txn_id")
        out["root_ok"] = root is not None and (root == earliest or root == out["details"].get("start_txn_id"))
    return out


def verify_report(scenario: Scenario, report: Dict[str, Any]) -> Dict[str, Any]:
    """Verify every hypothesis, re-rank verified ones first, and measure coverage."""
    hyps = sorted(report.get("hypotheses", []), key=lambda h: h.get("rank", 99))
    checks = [verify_hypothesis(scenario, h) for h in hyps]

    order = sorted(
        range(len(hyps)),
        key=lambda i: (0 if checks[i]["verified"] else 1 if checks[i]["verified"] is None else 2, i),
    )
    ranked = []
    for new_rank, i in enumerate(order, start=1):
        h = dict(hyps[i])
        h["original_rank"] = h.get("rank")
        h["rank"] = new_rank
        h["verification"] = checks[i]
        if checks[i]["verified"] and not checks[i]["root_ok"] and checks[i]["suggested_root_txn_id"]:
            h["root_txn_id_claimed"] = h.get("root_txn_id")
            h["root_txn_id"] = checks[i]["suggested_root_txn_id"]
        ranked.append(h)

    findings = len(scenario.result.findings)
    explained = sum(c["explains"] for c in checks if c["verified"])
    verified_any = any(c["verified"] for c in checks)
    return {
        "hypotheses": ranked,
        "verified_any": verified_any,
        "top_verified": bool(ranked and ranked[0]["verification"]["verified"]),
        "reranked": [h["original_rank"] for h in ranked] != sorted(h["original_rank"] for h in ranked),
        "findings_total": findings,
        "findings_explained": min(explained, findings),
    }


def feedback_for(verification: Dict[str, Any]) -> str:
    """Plain-text feedback for the Investigator when nothing was verified."""
    lines = []
    for h in verification["hypotheses"]:
        v = h["verification"]
        status = "no check available" if v["verified"] is None else ("PASSED" if v["verified"] else "FAILED")
        lines.append(f"- {h.get('mechanism')}: check {v['check'] or '-'} {status}. {v['summary']}")
    lines.append("Investigate again and propose different hypotheses, or explain why none of the checks fit.")
    return "\n".join(lines)
