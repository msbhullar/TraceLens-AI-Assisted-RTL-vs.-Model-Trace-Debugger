"""
TraceLens as an MCP server.

Every tool is read-only over the deterministic engine (parse -> align ->
detect -> localize) and returns small JSON results: windows of the trace,
not whole logs. A client first loads a log pair with `analyze_logs` (or
`analyze_log_files`, or `generate_demo_scenario`), gets a `scenario_id`,
and then investigates with the query and check tools.

The same tools back the TraceLens triage agents (M4/M5), so anything an
agent can do, Claude Desktop, Claude Code or any other MCP client can do too.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from app.detection.detector import DEFAULT_TIMING_THRESHOLD_NS
from app.parser.log_parser import LogParseError
from app.parser.mechanism_generator import BugMechanism, generate_mechanism_pair
from app.store import Scenario, ScenarioNotFound, ScenarioStore, default_store
from app.tools import checks, queries

INSTRUCTIONS = """\
TraceLens compares an RTL simulation log with a SystemC/TLM model log and finds where they diverge.

Workflow:
1. Load a log pair: analyze_logs (log text), analyze_log_files (paths), or generate_demo_scenario.
   Each returns a scenario_id and a summary.
2. Investigate: get_first_divergence, list_findings, get_window, get_register_history,
   get_state_trace, compare_field.
3. Test a root-cause hypothesis with run_check (see list_checks). A check passing is evidence;
   cite its evidence lines. Do not claim a root cause no check or event supports.

The earliest finding is not always the root cause: one bug often causes many findings,
and timing noise can create findings of its own.
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
LOADS = ToolAnnotations(readOnlyHint=False, idempotentHint=False, openWorldHint=False)

MAX_LOG_BYTES = 20 * 1024 * 1024


def _raw_log(scenario: Scenario, side: str) -> str:
    events = scenario.result.rtl_events if side == "rtl" else scenario.result.tlm_events
    return "\n".join(e.raw_line or "" for e in events)


def build_server(store: Optional[ScenarioStore] = None) -> MCPServer:
    """Create the TraceLens MCP server. Tests pass their own store."""
    store = store or default_store
    mcp = MCPServer(name="TraceLens", instructions=INSTRUCTIONS, version="0.3.0")

    def get(scenario_id: str) -> Scenario:
        try:
            return store.get(scenario_id)
        except ScenarioNotFound:
            raise ToolError(
                f"Unknown scenario_id {scenario_id!r}. Call list_scenarios or analyze_logs first."
            ) from None

    def add(rtl_log: str, tlm_log: str, threshold: int, name: Optional[str]) -> Dict[str, Any]:
        try:
            scenario = store.add(rtl_log, tlm_log, timing_threshold_ns=threshold, name=name)
        except LogParseError as e:
            raise ToolError(f"Could not parse log: {e}. See docs/log_format.md.") from None
        return queries.get_summary(scenario)

    # ----------------------------------------------------------------- loading

    @mcp.tool(annotations=LOADS)
    def analyze_logs(
        rtl_log: str,
        tlm_log: str,
        timing_threshold_ns: int = DEFAULT_TIMING_THRESHOLD_NS,
        name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Analyze an RTL log and a TLM log (full text, TraceLens format). Returns scenario_id and summary."""
        return add(rtl_log, tlm_log, timing_threshold_ns, name)

    @mcp.tool(annotations=LOADS)
    def analyze_log_files(
        rtl_path: str,
        tlm_path: str,
        timing_threshold_ns: int = DEFAULT_TIMING_THRESHOLD_NS,
        name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Analyze an RTL log file and a TLM log file on this machine. Returns scenario_id and summary."""
        texts = []
        for p in (rtl_path, tlm_path):
            path = Path(p).expanduser()
            if not path.is_file():
                raise ToolError(f"File not found: {p}")
            if path.stat().st_size > MAX_LOG_BYTES:
                raise ToolError(f"{p} is larger than {MAX_LOG_BYTES // (1024 * 1024)} MB")
            texts.append(path.read_text())
        return add(texts[0], texts[1], timing_threshold_ns, name or Path(rtl_path).stem)

    @mcp.tool(annotations=LOADS)
    def generate_demo_scenario(
        mechanisms: Optional[List[str]] = None,
        seed: int = 1,
        n_frames: int = 12,
        reveal_ground_truth: bool = False,
    ) -> Dict[str, Any]:
        """
        Create a synthetic RTL/TLM scenario with injected bug mechanisms for demos and practice.
        mechanisms: any of CONSTANT_TIME_SHIFT, BYTE_SWAP, STALE_REGISTER, STATE_SKIP,
        DROPPED_RESPONSE (empty for a clean pair). Ground truth is hidden unless reveal_ground_truth.
        """
        try:
            mechs = [BugMechanism(m.upper()) for m in (mechanisms or [])]
        except ValueError:
            raise ToolError(f"Unknown mechanism; choose from {[m.value for m in BugMechanism]}") from None
        rtl, tlm, labels = generate_mechanism_pair(mechs, n_frames=n_frames, seed=seed)
        summary = add(rtl, tlm, DEFAULT_TIMING_THRESHOLD_NS, f"demo seed={seed}")
        if reveal_ground_truth:
            summary["ground_truth"] = [
                {
                    "mechanism": l.mechanism.value,
                    "root_txn_id": l.root_txn_id,
                    "affected": len(l.affected_txn_ids),
                    "description": l.description,
                }
                for l in labels
            ]
        return summary

    # ----------------------------------------------------------------- queries

    @mcp.tool(annotations=READ_ONLY)
    def list_scenarios() -> Dict[str, Any]:
        """Scenarios loaded in this server, newest last."""
        return {
            "scenarios": [
                {
                    "scenario_id": s.scenario_id,
                    "name": s.name,
                    "created_at": s.created_at,
                    "total_findings": len(s.result.findings),
                }
                for s in store.list()
            ]
        }

    @mcp.tool(annotations=READ_ONLY)
    def get_summary(scenario_id: str) -> Dict[str, Any]:
        """Counts per mismatch type, first divergence and time range."""
        return queries.get_summary(get(scenario_id))

    @mcp.tool(annotations=READ_ONLY)
    def get_first_divergence(scenario_id: str) -> Dict[str, Any]:
        """The earliest finding with its RTL and TLM events (with line numbers)."""
        return queries.get_first_divergence(get(scenario_id))

    @mcp.tool(annotations=READ_ONLY)
    def list_findings(
        scenario_id: str,
        mismatch_type: Optional[str] = None,
        t_from: Optional[int] = None,
        t_to: Optional[int] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        """Time-ordered findings, optionally filtered by mismatch type and time window (ns). Max 50."""
        return queries.list_findings(get(scenario_id), mismatch_type, t_from, t_to, limit)

    @mcp.tool(annotations=READ_ONLY)
    def get_window(scenario_id: str, txn_id: str, radius: int = 3) -> Dict[str, Any]:
        """RTL and TLM events around one transaction, annotations included (radius 0-10)."""
        result = queries.get_window(get(scenario_id), txn_id, radius)
        if "error" in result:
            raise ToolError(result["error"])
        return result

    @mcp.tool(annotations=READ_ONLY)
    def get_register_history(
        scenario_id: str, addr: str, until_t: Optional[int] = None
    ) -> Dict[str, Any]:
        """Every access to one address in both traces, oldest first."""
        return queries.get_register_history(get(scenario_id), addr, until_t)

    @mcp.tool(annotations=READ_ONLY)
    def get_state_trace(
        scenario_id: str, t_from: Optional[int] = None, t_to: Optional[int] = None
    ) -> Dict[str, Any]:
        """Protocol state over time in both traces, within an optional time window (ns)."""
        return queries.get_state_trace(get(scenario_id), t_from, t_to)

    @mcp.tool(annotations=READ_ONLY)
    def compare_field(scenario_id: str, txn_id: str, field: str) -> Dict[str, Any]:
        """RTL vs TLM value of one field (timestamp_ns, addr, data, mode, state, event_type) of one transaction."""
        result = queries.compare_field(get(scenario_id), txn_id, field)
        if "error" in result:
            raise ToolError(result["error"])
        return result

    # ------------------------------------------------------------------ checks

    @mcp.tool(annotations=READ_ONLY)
    def list_checks() -> Dict[str, Any]:
        """Deterministic root-cause checks that run_check can run, with what each confirms."""
        return {
            "checks": [
                {"name": name, "description": (fn.__doc__ or "").strip().splitlines()[0]}
                for name, fn in checks.CHECKS.items()
            ]
        }

    @mcp.tool(annotations=READ_ONLY)
    def run_check(
        scenario_id: str, check: str, args: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Run one deterministic root-cause check, e.g. check="byte_swap", args={"addr": "0x0010"}.
        Returns passed, summary, the findings it explains, evidence and inferred details.
        """
        result = checks.run_check(get(scenario_id), check, **(args or {}))
        if "error" in result:
            raise ToolError(result["error"])
        return result

    # --------------------------------------------------------------- resources

    @mcp.resource("tracelens://scenarios/{scenario_id}/rtl", mime_type="text/plain")
    def rtl_log(scenario_id: str) -> str:
        """The RTL log of a scenario, as parsed."""
        return _raw_log(get(scenario_id), "rtl")

    @mcp.resource("tracelens://scenarios/{scenario_id}/tlm", mime_type="text/plain")
    def tlm_log(scenario_id: str) -> str:
        """The TLM log of a scenario, as parsed."""
        return _raw_log(get(scenario_id), "tlm")

    @mcp.resource("tracelens://scenarios/{scenario_id}/summary", mime_type="application/json")
    def summary_resource(scenario_id: str) -> str:
        """The analysis summary of a scenario."""
        return json.dumps(queries.get_summary(get(scenario_id)), indent=2)

    # ----------------------------------------------------------------- prompts

    @mcp.prompt()
    def triage_divergence(scenario_id: str) -> str:
        """Investigate a scenario and report its most likely root cause with evidence."""
        return f"""Triage TraceLens scenario {scenario_id}.

1. Call get_summary and get_first_divergence.
2. Look around the divergence with get_window, and with get_register_history or get_state_trace
   when an address or protocol state is involved.
3. Propose up to 3 root-cause hypotheses. For each, say which check would confirm it.
4. Run those checks with run_check. Keep only hypotheses a check or concrete events support.
5. Report: root cause, confidence, evidence (cite RTL/TLM line numbers and txn_ids), which findings
   it explains, any findings left unexplained, and where to look in the TLM model or RTL first.

Remember: the earliest finding is not always the root cause."""

    return mcp
