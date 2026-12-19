"""
Investigator agent tests. No network: the LLM is a scripted test double
or a fake SDK client; the tools are the real MCP server.
"""

import json
from types import SimpleNamespace

import pytest

from agents.investigator import SUBMIT, check_citations, investigate
from agents.llm import (
    AnthropicProvider,
    AssistantTurn,
    OpenAIProvider,
    ScriptedProvider,
    ToolCall,
    ToolSpec,
    make_provider,
)
from agents.policy import RulePolicyProvider
from agents.schemas import TriageReport, inline_json_schema
from app.parser.mechanism_generator import BugMechanism, generate_mechanism_pair
from app.store import ScenarioStore

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def store():
    return ScenarioStore()


def _load(store, mechs=(BugMechanism.STATE_SKIP,), seed=3):
    rtl, tlm, labels = generate_mechanism_pair(list(mechs), seed=seed)
    return store.add(rtl, tlm), labels


def _last_tool_json(transcript):
    return json.loads([m for m in transcript if m["role"] == "tool"][-1]["content"])


def _submit(args, cid="s"):
    return lambda t, tools: AssistantTurn(tool_calls=[ToolCall(cid, SUBMIT, args)])


def _report_from_fd(transcript, mechanism="STATE_SKIP"):
    fd = _last_tool_json(transcript)
    rtl, tlm = fd["rtl"][0], fd["tlm"][0]
    return {
        "summary": "TLM skips a state.",
        "hypotheses": [
            {
                "rank": 1,
                "cause": "TLM skips FILTER_ACTIVE",
                "mechanism": mechanism,
                "root_txn_id": rtl["txn_id"],
                "check": "state_skip",
                "evidence": [
                    {"source": "RTL", "line_no": rtl["line_no"], "txn_id": rtl["txn_id"]},
                    {"source": "TLM", "line_no": tlm["line_no"], "txn_id": tlm["txn_id"]},
                ],
                "confidence": 0.8,
            }
        ],
    }


async def test_scripted_investigation_submits_valid_report(store):
    sc, labels = _load(store)
    provider = ScriptedProvider(
        [
            lambda t, tools: AssistantTurn(
                tool_calls=[ToolCall("1", "get_first_divergence", {"scenario_id": sc.scenario_id})]
            ),
            lambda t, tools: AssistantTurn(tool_calls=[ToolCall("2", SUBMIT, _report_from_fd(t))]),
        ]
    )
    res = await investigate(sc.scenario_id, provider, store=store)
    assert res.stopped_reason == "submitted"
    assert [c.name for c in res.tool_calls] == ["get_first_divergence"]
    assert res.report["hypotheses"][0]["root_txn_id"] == labels[0].root_txn_id
    assert res.citations == {"total": 2, "valid": 2, "valid_rate": 1.0, "invalid": []}


async def test_agent_sees_no_loading_tools_and_has_submit(store):
    sc, _ = _load(store)
    seen = {}

    def first(t, tools):
        seen["names"] = {x.name for x in tools}
        return AssistantTurn(tool_calls=[ToolCall("s", SUBMIT, {"summary": "x", "hypotheses": [
            {"rank": 1, "cause": "c", "mechanism": "OTHER", "confidence": 0.1}]})])

    await investigate(sc.scenario_id, ScriptedProvider([first]), store=store)
    assert SUBMIT in seen["names"] and "run_check" in seen["names"]
    assert not seen["names"] & {"analyze_logs", "analyze_log_files", "generate_demo_scenario", "list_scenarios"}


async def test_invented_citation_is_flagged(store):
    sc, _ = _load(store)
    report = {"summary": "s", "hypotheses": [{"rank": 1, "cause": "c", "mechanism": "STATE_SKIP",
              "evidence": [{"source": "RTL", "line_no": 99999, "txn_id": "TXN9999"}], "confidence": 0.9}]}
    res = await investigate(sc.scenario_id, ScriptedProvider([_submit(report)]), store=store)
    assert res.citations["valid"] == 0 and res.citations["invalid"][0]["line_no"] == 99999


async def test_invalid_report_gets_error_then_resubmit(store):
    sc, _ = _load(store)
    good = {"summary": "s", "hypotheses": [{"rank": 1, "cause": "c", "mechanism": "OTHER", "confidence": 0.3}]}
    provider = ScriptedProvider([_submit({"summary": "missing hypotheses"}), _submit(good)])
    res = await investigate(sc.scenario_id, provider, store=store)
    assert res.stopped_reason == "submitted" and res.llm_calls == 2


async def test_tool_budget_is_enforced(store):
    sc, _ = _load(store)
    offered = []

    def call_many(t, tools):
        offered.append({x.name for x in tools})
        return AssistantTurn(
            tool_calls=[ToolCall(f"c{i}", "get_summary", {"scenario_id": sc.scenario_id}) for i in range(3)]
        )

    good = {"summary": "s", "hypotheses": [{"rank": 1, "cause": "c", "mechanism": "OTHER", "confidence": 0.3}]}
    provider = ScriptedProvider([call_many, call_many, _submit(good)])
    res = await investigate(sc.scenario_id, provider, store=store, max_tool_calls=4)
    assert len(res.tool_calls) == 4
    assert res.stopped_reason == "submitted"
    assert offered[0] != {SUBMIT}


async def test_no_report_after_nudge(store):
    sc, _ = _load(store)
    talk = lambda t, tools: AssistantTurn(text="I think it is a state bug.")
    res = await investigate(sc.scenario_id, ScriptedProvider([talk, talk]), store=store)
    assert res.stopped_reason == "no_report" and res.report is None


async def test_refusal_stops(store):
    sc, _ = _load(store)
    res = await investigate(
        sc.scenario_id, ScriptedProvider([lambda t, tools: AssistantTurn(stop_reason="refusal")]), store=store
    )
    assert res.stopped_reason == "refusal"


async def test_tool_errors_are_returned_to_model(store):
    sc, _ = _load(store)
    seen = {}

    def bad(t, tools):
        return AssistantTurn(tool_calls=[ToolCall("1", "get_summary", {"scenario_id": "nope"})])

    def after(t, tools):
        seen["err"] = [m for m in t if m["role"] == "tool"][-1]
        return AssistantTurn(tool_calls=[ToolCall("s", SUBMIT, {"summary": "s", "hypotheses": [
            {"rank": 1, "cause": "c", "mechanism": "OTHER", "confidence": 0.1}]})])

    res = await investigate(sc.scenario_id, ScriptedProvider([bad, after]), store=store)
    assert seen["err"]["is_error"] and res.tool_calls[0].is_error


async def test_provider_exception_becomes_error_result(store):
    sc, _ = _load(store)

    def boom(t, tools):
        raise RuntimeError("API down")

    res = await investigate(sc.scenario_id, ScriptedProvider([boom]), store=store)
    assert res.stopped_reason == "error" and "API down" in res.error


@pytest.mark.parametrize("mech", list(BugMechanism))
async def test_rule_policy_end_to_end(store, mech):
    sc, labels = _load(store, [mech], seed=21)
    res = await investigate(sc.scenario_id, RulePolicyProvider(), store=store)
    top = res.report["hypotheses"][0]
    assert top["mechanism"] == mech.value
    assert res.citations["valid_rate"] == 1.0


async def test_rule_policy_clean_reports_other(store):
    sc, _ = _load(store, [])
    res = await investigate(sc.scenario_id, RulePolicyProvider(), store=store)
    assert res.report["hypotheses"][0]["mechanism"] == "OTHER"


def test_check_citations_counts(store):
    sc, _ = _load(store)
    ev = sc.result.rtl_events[0]
    report = TriageReport.model_validate({"summary": "s", "hypotheses": [{"rank": 1, "cause": "c",
        "mechanism": "OTHER", "confidence": 0.5,
        "evidence": [{"source": "RTL", "line_no": ev.line_no, "txn_id": ev.txn_id},
                     {"source": "TLM", "line_no": ev.line_no, "txn_id": "WRONG"}]}]})
    c = check_citations(store, sc.scenario_id, report)
    assert (c["total"], c["valid"]) == (2, 1)


def test_submit_schema_is_inlined():
    schema = inline_json_schema(TriageReport)
    assert "$ref" not in json.dumps(schema) and "$defs" not in schema


# ------------------------------------------------------------------ providers

TOOLS = [ToolSpec("get_summary", "d", {"type": "object", "properties": {}})]
TRANSCRIPT = [
    {"role": "user", "content": "go"},
    {"role": "assistant", "text": "", "tool_calls": [ToolCall("a", "get_summary", {"x": 1}),
                                                     ToolCall("b", "get_summary", {})], "raw": None},
    {"role": "tool", "tool_call_id": "a", "name": "get_summary", "content": "r1", "is_error": False},
    {"role": "tool", "tool_call_id": "b", "name": "get_summary", "content": "r2", "is_error": True},
]


def test_openai_provider_converts_and_parses():
    captured = {}

    class Completions:
        def create(self, **kw):
            captured.update(kw)
            msg = SimpleNamespace(content=None, tool_calls=[SimpleNamespace(
                id="t1", function=SimpleNamespace(name="get_summary", arguments='{"scenario_id": "s"}'))])
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="tool_calls")],
                                   usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5))

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    turn = OpenAIProvider(model="m", client=client).complete("sys", TRANSCRIPT, TOOLS)
    msgs = captured["messages"]
    assert msgs[0] == {"role": "system", "content": "sys"}
    assert msgs[2]["tool_calls"][0]["function"]["arguments"] == '{"x": 1}'
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool", "tool"]
    assert captured["tools"][0]["function"]["name"] == "get_summary"
    assert turn.tool_calls[0].args == {"scenario_id": "s"} and turn.input_tokens == 10


def test_anthropic_provider_converts_and_parses():
    captured = {}

    class Messages:
        def create(self, **kw):
            captured.update(kw)
            content = [SimpleNamespace(type="thinking", thinking=""),
                       SimpleNamespace(type="text", text="checking"),
                       SimpleNamespace(type="tool_use", id="tu1", name="get_summary", input={"scenario_id": "s"})]
            return SimpleNamespace(content=content, stop_reason="tool_use",
                                   usage=SimpleNamespace(input_tokens=20, output_tokens=7))

    client = SimpleNamespace(beta=SimpleNamespace(messages=Messages()))
    turn = AnthropicProvider(model="claude-opus-5-5", client=client, effort="medium").complete("sys", TRANSCRIPT, TOOLS)
    msgs = captured["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    results = msgs[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"]  # one user message for all results
    assert results[1]["is_error"] is True and "is_error" not in results[0]
    assert msgs[1]["content"][0] == {"type": "tool_use", "id": "a", "name": "get_summary", "input": {"x": 1}}
    assert captured["system"] == "sys" and captured["fallbacks"] == "default"
    assert captured["tools"][0]["input_schema"] == TOOLS[0].parameters
    assert turn.text == "checking" and turn.tool_calls[0].id == "tu1"
    assert turn.raw is not None and turn.input_tokens == 20


def test_anthropic_replays_raw_content():
    raw = [{"type": "tool_use", "id": "z", "name": "n", "input": {}}]
    msgs = AnthropicProvider._messages([{"role": "user", "content": "go"},
                                        {"role": "assistant", "text": "", "tool_calls": [], "raw": raw}])
    assert msgs[1]["content"] is raw


def test_make_provider_unknown():
    with pytest.raises(ValueError):
        make_provider("nope")
