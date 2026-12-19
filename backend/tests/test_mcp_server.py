"""
Calls the TraceLens MCP server through a real MCP client (in-memory
transport), the same way Claude Desktop or the agents will.
"""

import json

import pytest
from mcp import Client

from app.parser.mechanism_generator import REGISTERS, BugMechanism, generate_mechanism_pair
from app.store import ScenarioStore
from mcp_server import build_server

pytestmark = pytest.mark.anyio

EXPECTED_TOOLS = {
    "analyze_logs",
    "analyze_log_files",
    "generate_demo_scenario",
    "list_scenarios",
    "get_summary",
    "get_first_divergence",
    "list_findings",
    "get_window",
    "get_register_history",
    "get_state_trace",
    "compare_field",
    "list_checks",
    "run_check",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def server():
    return build_server(ScenarioStore())


def data(result):
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


async def _load(client, mechs, seed=3):
    rtl, tlm, labels = generate_mechanism_pair(mechs, seed=seed)
    summary = data(await client.call_tool("analyze_logs", {"rtl_log": rtl, "tlm_log": tlm}))
    return summary, labels


async def test_lists_all_tools_with_read_only_hints(server):
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == EXPECTED_TOOLS
    assert tools["get_window"].annotations.read_only_hint is True
    assert tools["analyze_logs"].annotations.read_only_hint is False


async def test_server_instructions_explain_the_workflow(server):
    async with Client(server) as c:
        assert "scenario_id" in (c.instructions or "")


async def test_analyze_then_investigate_then_confirm(server):
    async with Client(server) as c:
        summary, labels = await _load(c, [BugMechanism.STATE_SKIP])
        sid = summary["scenario_id"]
        assert summary["findings_by_type"] == {"STATE_MISMATCH": len(labels[0].affected_txn_ids)}

        fd = data(await c.call_tool("get_first_divergence", {"scenario_id": sid}))
        assert fd["first_divergence"]["txn_ids"] == [labels[0].root_txn_id]

        window = data(
            await c.call_tool("get_window", {"scenario_id": sid, "txn_id": labels[0].root_txn_id})
        )
        assert window["rtl"] and window["tlm"]

        check = data(await c.call_tool("run_check", {"scenario_id": sid, "check": "state_skip"}))
        assert check["passed"] is True
        assert check["details"]["skipped_states"] == ["FILTER_ACTIVE"]


async def test_run_check_with_args(server):
    async with Client(server) as c:
        summary, _ = await _load(c, [BugMechanism.BYTE_SWAP])
        result = data(
            await c.call_tool(
                "run_check",
                {"scenario_id": summary["scenario_id"], "check": "byte_swap", "args": {"addr": REGISTERS["KEY0"]}},
            )
        )
    assert result["passed"] is True


async def test_register_history_and_state_trace(server):
    async with Client(server) as c:
        summary, _ = await _load(c, [BugMechanism.STALE_REGISTER])
        sid = summary["scenario_id"]
        hist = data(await c.call_tool("get_register_history", {"scenario_id": sid, "addr": REGISTERS["KEY0"]}))
        states = data(await c.call_tool("get_state_trace", {"scenario_id": sid}))
    assert hist["rtl"] and states["rtl"]


async def test_list_findings_and_compare_field(server):
    async with Client(server) as c:
        summary, labels = await _load(c, [BugMechanism.CONSTANT_TIME_SHIFT])
        sid = summary["scenario_id"]
        page = data(await c.call_tool("list_findings", {"scenario_id": sid, "limit": 3}))
        cmp = data(
            await c.call_tool(
                "compare_field", {"scenario_id": sid, "txn_id": labels[0].root_txn_id, "field": "timestamp_ns"}
            )
        )
    assert page["returned"] == 3 and page["total"] > 3
    assert cmp["equal"] is False


async def test_errors_are_tool_errors_with_useful_messages(server):
    async with Client(server) as c:
        unknown = await c.call_tool("get_summary", {"scenario_id": "nope"})
        assert unknown.is_error and "list_scenarios" in unknown.content[0].text

        bad_log = await c.call_tool("analyze_logs", {"rtl_log": "garbage", "tlm_log": "garbage"})
        assert bad_log.is_error and "parse" in bad_log.content[0].text.lower()

        summary, _ = await _load(c, [])
        bad_check = await c.call_tool("run_check", {"scenario_id": summary["scenario_id"], "check": "nope"})
        assert bad_check.is_error and "available" in bad_check.content[0].text


async def test_demo_scenario_hides_ground_truth_by_default(server):
    async with Client(server) as c:
        hidden = data(await c.call_tool("generate_demo_scenario", {"mechanisms": ["byte_swap"]}))
        shown = data(
            await c.call_tool(
                "generate_demo_scenario", {"mechanisms": ["BYTE_SWAP"], "reveal_ground_truth": True}
            )
        )
        listed = data(await c.call_tool("list_scenarios", {}))
    assert "ground_truth" not in hidden
    assert shown["ground_truth"][0]["mechanism"] == "BYTE_SWAP"
    assert len(listed["scenarios"]) == 2


async def test_analyze_log_files(server, tmp_path):
    rtl, tlm, _ = generate_mechanism_pair([BugMechanism.DROPPED_RESPONSE], seed=3)
    (tmp_path / "run.rtl.log").write_text(rtl)
    (tmp_path / "run.tlm.log").write_text(tlm)
    async with Client(server) as c:
        summary = data(
            await c.call_tool(
                "analyze_log_files",
                {"rtl_path": str(tmp_path / "run.rtl.log"), "tlm_path": str(tmp_path / "run.tlm.log")},
            )
        )
        missing = await c.call_tool("analyze_log_files", {"rtl_path": "/no/such", "tlm_path": "/no/such"})
    assert set(summary["findings_by_type"]) == {"MISSING_TRANSACTION"}
    assert summary["name"] == "run.rtl"
    assert missing.is_error


async def test_resources_and_prompt(server):
    async with Client(server) as c:
        summary, _ = await _load(c, [BugMechanism.STATE_SKIP])
        sid = summary["scenario_id"]
        templates = {t.uri_template for t in (await c.list_resource_templates()).resource_templates}
        assert "tracelens://scenarios/{scenario_id}/rtl" in templates

        rtl = await c.read_resource(f"tracelens://scenarios/{sid}/rtl")
        assert len(rtl.contents[0].text.splitlines()) == summary["rtl_events"]
        assert "PKT_RX" in rtl.contents[0].text
        res_summary = json.loads((await c.read_resource(f"tracelens://scenarios/{sid}/summary")).contents[0].text)
        assert res_summary["scenario_id"] == sid

        prompt = await c.get_prompt("triage_divergence", {"scenario_id": sid})
        assert sid in prompt.messages[0].content.text


async def test_stdio_transport_end_to_end():
    """Launch `python -m mcp_server` as a subprocess, as Claude Desktop does."""
    import sys
    from pathlib import Path

    from mcp import StdioServerParameters

    backend_dir = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server"],
        cwd=str(backend_dir),
        env={"PYTHONPATH": str(backend_dir)},
    )
    async with Client(params) as c:
        summary = data(await c.call_tool("generate_demo_scenario", {"mechanisms": ["STATE_SKIP"]}))
        assert summary["findings_by_type"]["STATE_MISMATCH"] > 0
