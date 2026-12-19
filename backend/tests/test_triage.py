"""
Verifier, report writer, triage loop and the triage API. No network: the
LLM is a scripted test double or the rule policy.
"""

import json

import pytest
from fastapi.testclient import TestClient

from agents.investigator import SUBMIT
from agents.llm import AssistantTurn, ScriptedProvider, ToolCall
from agents.policy import RulePolicyProvider
from agents.report import render_markdown
from agents.triage import TriageStore, run_triage
from agents.verifier import feedback_for, verify_hypothesis, verify_report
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


def _hyp(mechanism, root=None, rank=1, confidence=0.8):
    return {"rank": rank, "cause": "c", "mechanism": mechanism, "root_txn_id": root, "confidence": confidence}


def _report(*hyps):
    return {"summary": "s", "hypotheses": list(hyps)}


def _submit(report):
    return lambda t, tools: AssistantTurn(tool_calls=[ToolCall("s", SUBMIT, report)])


# ---------------------------------------------------------------- verifier


def test_true_hypothesis_is_verified_and_root_corrected(store):
    sc, labels = _load(store)
    v = verify_hypothesis(sc, _hyp("STATE_SKIP", root="TXN0000"))
    assert v["verified"] is True and v["check"] == "state_skip"
    assert v["root_ok"] is False and v["suggested_root_txn_id"] == labels[0].root_txn_id


def test_false_hypothesis_fails(store):
    sc, _ = _load(store)
    v = verify_hypothesis(sc, _hyp("BYTE_SWAP"))
    assert v["verified"] is False


def test_unknown_mechanism_needs_human(store):
    sc, _ = _load(store)
    v = verify_hypothesis(sc, _hyp("OTHER"))
    assert v["verified"] is None and v["check"] is None


def test_bad_check_args_fall_back_to_defaults(store):
    sc, _ = _load(store)
    h = _hyp("STATE_SKIP")
    h["check_args"] = {"nonsense": 1}
    assert verify_hypothesis(sc, h)["verified"] is True


def test_verify_report_reranks_verified_first(store):
    sc, labels = _load(store)
    v = verify_report(sc, _report(_hyp("BYTE_SWAP", rank=1), _hyp("OTHER", rank=2), _hyp("STATE_SKIP", rank=3)))
    assert [h["mechanism"] for h in v["hypotheses"]] == ["STATE_SKIP", "OTHER", "BYTE_SWAP"]
    assert v["hypotheses"][0]["original_rank"] == 3 and v["reranked"] and v["top_verified"]
    assert v["hypotheses"][0]["root_txn_id"] == labels[0].root_txn_id
    assert v["findings_explained"] == v["findings_total"]


def test_feedback_names_failed_checks(store):
    sc, _ = _load(store)
    text = feedback_for(verify_report(sc, _report(_hyp("BYTE_SWAP"))))
    assert "BYTE_SWAP" in text and "FAILED" in text


# ------------------------------------------------------------ triage loop


async def test_triage_retries_with_feedback_after_failed_verification(store):
    sc, labels = _load(store)
    seen = {}

    def second(t, tools):
        seen["first_message"] = t[0]["content"]
        return AssistantTurn(tool_calls=[ToolCall("s2", SUBMIT, _report(_hyp("STATE_SKIP", labels[0].root_txn_id)))])

    provider = ScriptedProvider([_submit(_report(_hyp("BYTE_SWAP"))), second])
    sess = await run_triage(sc.scenario_id, provider, store=store)
    assert sess.rounds == 2 and sess.status == "pending_review" and sess.top_verified
    assert "verifier" in seen["first_message"] and "BYTE_SWAP" in seen["first_message"]
    assert sess.report["hypotheses"][0]["mechanism"] == "STATE_SKIP"
    assert [r["verified_any"] for r in sess.rounds_log] == [False, True]


async def test_triage_without_verifier_keeps_one_round(store):
    sc, _ = _load(store)
    sess = await run_triage(sc.scenario_id, ScriptedProvider([_submit(_report(_hyp("BYTE_SWAP")))]), store=store, verify=False)
    assert sess.rounds == 1 and not sess.top_verified
    assert "verification" not in sess.report["hypotheses"][0]


async def test_unverified_after_all_rounds_is_still_reviewable(store):
    sc, _ = _load(store)
    bad = _report(_hyp("BYTE_SWAP"))
    sess = await run_triage(sc.scenario_id, ScriptedProvider([_submit(bad), _submit(bad)]), store=store)
    assert sess.rounds == 2 and sess.status == "pending_review" and not sess.top_verified


async def test_rule_policy_two_bugs_and_markdown(store):
    sc, labels = _load(store, (BugMechanism.CONSTANT_TIME_SHIFT, BugMechanism.STATE_SKIP), seed=5)
    sess = await run_triage(sc.scenario_id, RulePolicyProvider(), store=store)
    assert sess.top_verified and sess.rounds == 1
    assert {h["mechanism"] for h in sess.report["hypotheses"][:2]} == {l.mechanism.value for l in labels}
    md = render_markdown(sc, sess.to_dict())
    assert md.startswith("# ") and "Verified" in md and "| " in md


async def test_verdicts_write_labels(store, tmp_path):
    sc, _ = _load(store)
    ts = TriageStore(labels_path=tmp_path / "labels.jsonl")
    sess = ts.add(await run_triage(sc.scenario_id, RulePolicyProvider(), store=store))
    with pytest.raises(ValueError):
        ts.record_verdict(sess.triage_id, "edit")
    with pytest.raises(ValueError):
        ts.record_verdict(sess.triage_id, "maybe")
    ts.record_verdict(sess.triage_id, "edit", mechanism="DROPPED_RESPONSE", note="engineer knows better")
    assert ts.get(sess.triage_id).status == "edited"
    label = json.loads((tmp_path / "labels.jsonl").read_text().splitlines()[-1])
    assert label["verdict"] == "edit" and label["final_mechanism"] == "DROPPED_RESPONSE"
    assert label["agent_mechanism"] == "STATE_SKIP"


# -------------------------------------------------------------------- API


@pytest.fixture
def client(tmp_path, monkeypatch):
    from agents import triage
    from app.main import app

    monkeypatch.setattr(triage.default_triage_store, "labels_path", tmp_path / "labels.jsonl")
    return TestClient(app)


def test_api_full_triage_flow(client, tmp_path):
    r = client.post("/scenarios", json={"demo": {"mechanisms": ["STATE_SKIP"], "seed": 3}})
    assert r.status_code == 200, r.text
    sid = r.json()["scenario_id"]
    assert client.get(f"/scenarios/{sid}").json()["scenario_id"] == sid

    r = client.post("/triage", json={"scenario_id": sid, "provider": "rule-policy"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending_review" and body["top_verified"]
    assert body["markdown"].startswith("# ")

    tid = body["triage_id"]
    assert client.get(f"/triage/{tid}").json()["triage_id"] == tid
    r = client.post(f"/triage/{tid}/verdict", json={"verdict": "accept"})
    assert r.status_code == 200 and r.json()["status"] == "accepted"
    assert (tmp_path / "labels.jsonl").exists()


def test_api_errors(client, monkeypatch):
    assert client.post("/scenarios", json={}).status_code == 422
    assert client.post("/scenarios", json={"demo": {"mechanisms": ["NOPE"]}}).status_code == 422
    assert client.post("/scenarios", json={"rtl_log": "garbage", "tlm_log": ""}).status_code == 422
    assert client.get("/scenarios/s_missing").status_code == 404
    assert client.post("/triage", json={"scenario_id": "s_missing", "provider": "rule-policy"}).status_code == 404
    assert client.get("/triage/t_missing").status_code == 404
    assert client.post("/triage/t_missing/verdict", json={"verdict": "accept"}).status_code == 404

    sid = client.post("/scenarios", json={"demo": {"mechanisms": [], "seed": 1}}).json()["scenario_id"]
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert client.post("/triage", json={"scenario_id": sid, "provider": "openai"}).status_code == 503


def test_api_trace_and_findings(client):
    sid = client.post("/scenarios", json={"demo": {"mechanisms": ["DROPPED_RESPONSE"], "seed": 2}}).json()["scenario_id"]
    trace = client.get(f"/scenarios/{sid}/trace").json()
    kinds = {r["kind"] for r in trace["rows"]}
    assert {"pair", "rtl_only", "annotation"} <= kinds
    assert all(r["tlm"] is None and r["mismatches"] == ["MISSING_TRANSACTION"] for r in trace["rows"] if r["kind"] == "rtl_only")
    ts = [r["t_ns"] for r in trace["rows"]]
    assert ts == sorted(ts)
    findings = client.get(f"/scenarios/{sid}/findings").json()
    assert findings["total"] == len(findings["findings"]) > 0
    assert client.get("/scenarios/s_missing/trace").status_code == 404


def test_api_rtl_examples(client):
    ex = client.get("/examples").json()
    names = {e["name"] for e in ex["examples"]}
    assert "state_skip" in names and ex["regression_tests"] == 24
    s = client.post("/scenarios", json={"example": "state_skip"}).json()
    assert s["findings_by_type"] == {"STATE_MISMATCH": 12}
    assert client.post("/scenarios", json={"example": "nope"}).status_code == 404
    b = client.post("/batches", json={"rtl_regression": True}).json()
    assert b["scenarios"] == 24 and b["agent_runs"] <= 8
