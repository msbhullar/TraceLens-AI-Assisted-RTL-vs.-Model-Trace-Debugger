"""
Report writer: turns a verified triage into a Markdown report.

Deterministic on purpose: the only free text comes from the Investigator's
own report fields; every table row is built from the scenario and the
verifier, so the report cannot add claims the evidence doesn't support.
"""

from typing import Any, Dict, List

from app.store import Scenario


def _line(scenario: Scenario, source: str, line_no: int) -> str:
    events = scenario.result.rtl_events if source == "RTL" else scenario.result.tlm_events
    for e in events:
        if e.line_no == line_no:
            return e.raw_line or ""
    return "(line not found)"


def _md_escape(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def render_markdown(scenario: Scenario, session: Dict[str, Any]) -> str:
    report = session.get("report")
    lines: List[str] = [f"# TraceLens triage: {scenario.name or scenario.scenario_id}", ""]
    total = len(scenario.result.findings)
    fd = scenario.result.localization.first_divergence

    lines += [
        f"- **Scenario:** `{scenario.scenario_id}`",
        f"- **Findings:** {total}"
        + (f", first divergence at t={int(fd.timestamp_ns)} ns ({fd.finding.mismatch_type.value if hasattr(fd.finding.mismatch_type, 'value') else fd.finding.mismatch_type})" if fd else ""),
        f"- **Agent:** {session.get('provider')} / {session.get('model')}, {session.get('rounds', 1)} round(s), "
        f"{session.get('tool_calls', 0)} tool calls",
        f"- **Review status:** {session.get('status', 'pending_review')}",
        "",
    ]

    if not report:
        lines += ["No report was produced.", f"Reason: {session.get('stopped_reason')}", ""]
        return "\n".join(lines)

    hyps = report["hypotheses"]
    top = hyps[0]
    v = top.get("verification", {})
    verdict = (
        "Verified by a deterministic check"
        if v.get("verified")
        else "Not verified, needs review" if v.get("verified") is None else "Check failed, needs review"
    )
    lines += [
        "## Root cause",
        "",
        f"**{top.get('mechanism')}**: {top.get('cause', '')}",
        "",
        f"- **Status:** {verdict}",
        f"- **Root transaction:** {top.get('root_txn_id') or 'unknown'}"
        + (f" (agent said {top['root_txn_id_claimed']})" if top.get("root_txn_id_claimed") else ""),
        f"- **Confidence (agent):** {top.get('confidence', 0):.2f}",
        f"- **Findings explained:** {session.get('findings_explained', 0)} of {total}",
        "",
        report.get("summary", ""),
        "",
        "## Hypotheses",
        "",
        "| Rank | Mechanism | Check | Result | Explains | Confidence |",
        "|---|---|---|---|---|---|",
    ]
    for h in hyps:
        hv = h.get("verification", {})
        result = {True: "passed", False: "failed", None: "no check"}[hv.get("verified")]
        lines.append(
            f"| {h['rank']} | {h.get('mechanism')} | {hv.get('check') or '-'} | {result} | "
            f"{hv.get('explains', 0)} | {h.get('confidence', 0):.2f} |"
        )

    if v.get("summary"):
        lines += ["", f"Verifier: {v['summary']}"]

    lines += ["", "## Evidence", "", "| Log | Line | Txn | Content | Note |", "|---|---|---|---|---|"]
    for ev in top.get("evidence", []):
        lines.append(
            f"| {ev['source']} | {ev['line_no']} | {ev['txn_id']} | `{_md_escape(_line(scenario, ev['source'], ev['line_no']))}` | "
            f"{_md_escape(ev.get('note', ''))} |"
        )
    cites = session.get("citations") or {}
    if cites.get("invalid"):
        lines += ["", f"**Warning:** {len(cites['invalid'])} cited line(s) do not exist in the logs."]

    if report.get("unexplained"):
        lines += ["", "## Not explained", "", report["unexplained"]]
    if report.get("where_to_look"):
        lines += ["", "## Where to look", "", report["where_to_look"]]
    if session.get("verdict_note"):
        lines += ["", "## Reviewer note", "", session["verdict_note"]]
    lines.append("")
    return "\n".join(lines)
