"""
The Investigator agent.

A tool-calling loop over the TraceLens MCP server: the agent reads the
first divergence, explores the traces, runs deterministic checks, and ends
by calling `submit_report` with up to three ranked root-cause hypotheses.

It talks to the tools through a real MCP client (in-process by default),
so it uses exactly what Claude Desktop or any other MCP client would see.
Loading tools are hidden from it: the scenario is loaded before it starts.

Afterwards every cited log line is checked against the scenario, so a
hypothesis that cites a line that doesn't exist, or doesn't say what is
claimed, is flagged.
"""

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

import anyio
from mcp import Client
from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from agents.llm import AssistantTurn, LLMProvider, ToolSpec
from agents.schemas import TriageReport, inline_json_schema
from app.store import ScenarioStore, default_store
from mcp_server import build_server

DEFAULT_MAX_TOOL_CALLS = 8
MAX_TOOL_RESULT_CHARS = 6000
HIDDEN_TOOLS = {"analyze_logs", "analyze_log_files", "generate_demo_scenario", "list_scenarios"}
SUBMIT = "submit_report"

SYSTEM_PROMPT = """\
You are the TraceLens Investigator, helping a hardware verification engineer find why an RTL
simulation and a SystemC/TLM reference model diverge.

You have read-only tools over one analyzed scenario. Work like an engineer:
1. Start with get_summary and get_first_divergence.
2. Look at context around suspicious transactions (get_window, get_register_history,
   get_state_trace, list_findings, compare_field).
3. Form hypotheses about the root cause. One bug usually causes many findings, and timing
   noise can create findings of its own, so the earliest finding is not always the cause.
4. Test each hypothesis with run_check when a check fits (list_checks shows them). A passing
   check is strong evidence; a failing one rules a mechanism out.
5. Finish by calling submit_report. Rank up to 3 hypotheses. Cite evidence only with line
   numbers and txn_ids that appeared in tool results. Use mechanism OTHER if none fits.

Be efficient: you have a limited number of tool calls. Never invent log lines."""


@dataclass
class ToolCallRecord:
    name: str
    args: Dict[str, Any]
    is_error: bool
    ms: int


@dataclass
class TriageResult:
    scenario_id: str
    provider: str
    model: str
    report: Optional[Dict[str, Any]]
    stopped_reason: str  # submitted | budget_exhausted | no_report | refusal | error
    tool_calls: List[ToolCallRecord] = field(default_factory=list)
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    citations: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _tool_specs(mcp_tools) -> List[ToolSpec]:
    specs = [
        ToolSpec(t.name, t.description or "", t.input_schema)
        for t in mcp_tools
        if t.name not in HIDDEN_TOOLS
    ]
    specs.append(
        ToolSpec(
            SUBMIT,
            "Submit your final triage report. Call this exactly once, when you are done.",
            inline_json_schema(TriageReport),
        )
    )
    return specs


def check_citations(store: ScenarioStore, scenario_id: str, report: TriageReport) -> Dict[str, Any]:
    """Every cited (source, line_no, txn_id) must exist in that log."""
    result = store.get(scenario_id).result
    lines = {
        "RTL": {e.line_no: e.txn_id for e in result.rtl_events},
        "TLM": {e.line_no: e.txn_id for e in result.tlm_events},
    }
    total, invalid = 0, []
    for h in report.hypotheses:
        for ev in h.evidence:
            total += 1
            if lines[ev.source].get(ev.line_no) != ev.txn_id:
                invalid.append({"rank": h.rank, "source": ev.source, "line_no": ev.line_no, "txn_id": ev.txn_id})
    return {
        "total": total,
        "valid": total - len(invalid),
        "valid_rate": (total - len(invalid)) / total if total else None,
        "invalid": invalid,
    }


async def investigate(
    scenario_id: str,
    provider: LLMProvider,
    store: Optional[ScenarioStore] = None,
    server: Optional[MCPServer] = None,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    feedback: Optional[str] = None,
) -> TriageResult:
    """
    Run the Investigator on a scenario already in `store`. `feedback` carries
    the verifier's findings from a previous round, if any.
    """
    store = store or default_store
    server = server or build_server(store)
    result = TriageResult(scenario_id, provider.name, provider.model, None, "no_report")
    start = time.perf_counter()

    transcript: List[Dict[str, Any]] = [
        {
            "role": "user",
            "content": f"Triage TraceLens scenario {scenario_id}. You may use up to "
            f"{max_tool_calls} tool calls before you must submit_report."
            + (f"\n\nA previous attempt was checked by the verifier:\n{feedback}" if feedback else ""),
        }
    ]
    nudged = False

    try:
        async with Client(server) as client:
            all_tools = _tool_specs((await client.list_tools()).tools)
            submit_only = [t for t in all_tools if t.name == SUBMIT]

            while True:
                budget_left = max_tool_calls - len(result.tool_calls)
                tools = all_tools if budget_left > 0 else submit_only
                try:
                    turn: AssistantTurn = await anyio.to_thread.run_sync(
                        provider.complete, SYSTEM_PROMPT, transcript, tools
                    )
                except Exception as e:  # API error, auth, rate limit after SDK retries
                    result.stopped_reason = "error"
                    result.error = f"{type(e).__name__}: {e}"
                    break
                result.llm_calls += 1
                result.input_tokens += turn.input_tokens
                result.output_tokens += turn.output_tokens
                transcript.append(
                    {"role": "assistant", "text": turn.text, "tool_calls": turn.tool_calls, "raw": turn.raw}
                )

                if turn.stop_reason == "refusal":
                    result.stopped_reason = "refusal"
                    break

                if not turn.tool_calls:
                    if nudged:
                        result.stopped_reason = "no_report"
                        break
                    nudged = True
                    transcript.append({"role": "user", "content": f"Please finish by calling {SUBMIT}."})
                    continue

                submitted = False
                for call in turn.tool_calls:
                    if call.name == SUBMIT:
                        try:
                            report = TriageReport.model_validate(call.args)
                        except ValidationError as e:
                            transcript.append(
                                _tool_msg(call, f"Invalid report, fix and resubmit: {e.errors()[:3]}", True)
                            )
                            continue
                        result.report = report.model_dump()
                        result.citations = check_citations(store, scenario_id, report)
                        result.stopped_reason = "submitted"
                        transcript.append(_tool_msg(call, "Report received.", False))
                        submitted = True
                        continue

                    if len(result.tool_calls) >= max_tool_calls:
                        transcript.append(
                            _tool_msg(call, f"Tool budget used up. Call {SUBMIT} now.", True)
                        )
                        continue

                    t0 = time.perf_counter()
                    try:
                        res = await client.call_tool(call.name, call.args)
                        text = "\n".join(getattr(c, "text", "") for c in res.content)
                        is_error = bool(res.is_error)
                    except Exception as e:  # transport or validation problem: tell the model
                        text, is_error = f"Tool call failed: {e}", True
                    result.tool_calls.append(
                        ToolCallRecord(call.name, call.args, is_error, int((time.perf_counter() - t0) * 1000))
                    )
                    if len(text) > MAX_TOOL_RESULT_CHARS:
                        text = text[:MAX_TOOL_RESULT_CHARS] + "\n...[truncated]"
                    transcript.append(_tool_msg(call, text, is_error))

                if submitted:
                    break
                if result.llm_calls > max_tool_calls + 4:  # hard stop against loops
                    result.stopped_reason = "budget_exhausted"
                    break
    except Exception as e:  # MCP transport failures
        leaf = e
        while isinstance(leaf, BaseExceptionGroup) and leaf.exceptions:
            leaf = leaf.exceptions[0]
        result.stopped_reason = "error"
        result.error = f"{type(leaf).__name__}: {leaf}"

    result.seconds = round(time.perf_counter() - start, 2)
    return result


def _tool_msg(call, content: str, is_error: bool) -> Dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": call.id,
        "name": call.name,
        "content": content if isinstance(content, str) else json.dumps(content),
        "is_error": is_error,
    }


def investigate_sync(scenario_id: str, provider: LLMProvider, **kwargs) -> TriageResult:
    """Blocking wrapper for scripts and the API."""
    return anyio.run(lambda: investigate(scenario_id, provider, **kwargs))
