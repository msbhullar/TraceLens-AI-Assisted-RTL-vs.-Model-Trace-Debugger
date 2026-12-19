"""Batch supervisor, clustering benchmark and batch API. No network."""

import anyio
import pytest
from fastapi.testclient import TestClient

from agents.batch import CLEAN, UNCONFIRMED, check_signature, fingerprint, render_markdown, run_batch
from agents.llm import AssistantTurn, ScriptedProvider, ToolCall
from agents.investigator import SUBMIT
from agents.policy import RulePolicyProvider
from app.parser.mechanism_generator import BugMechanism as B
from app.parser.mechanism_generator import generate_mechanism_pair
from app.store import ScenarioStore
from evals.batch_eval import ari, build_run, evaluate
from evals.dataset import apply_timing_jitter


def _store(plan, jitter=0):
    st = ScenarioStore()
    ids = []
    for i, mechs in enumerate(plan):
        rtl, tlm, _ = generate_mechanism_pair(mechs, seed=200 + i)
        ids.append(st.add(rtl, apply_timing_jitter(tlm, jitter, 200 + i), name=f"t{i}").scenario_id)
    return st, ids


def _batch(st, ids, factory=RulePolicyProvider, **kw):
    return anyio.run(lambda: run_batch(ids, factory, store=st, **kw))


def test_one_agent_run_per_bug_and_clean_skipped():
    plan = [[B.STATE_SKIP]] * 4 + [[B.BYTE_SWAP]] * 3 + [[]] * 2
    st, ids = _store(plan)
    res = _batch(st, ids)
    labels = res.assignments()
    assert [labels[i] for i in ids] == ["STATE_SKIP"] * 4 + ["BYTE_SWAP"] * 3 + [CLEAN] * 2
    assert res.agent_runs == 2 and res.confirmed_in_code == 5
    big = res.clusters[0]
    assert big.label == "STATE_SKIP" and big.size == 4 and big.cluster_id == "c1"
    assert {m.how for m in big.members} == {"triaged", "confirmed"}
    assert all(m.root_txn_ids for m in big.members)
    assert "STATE_SKIP" in render_markdown(res)


def test_extra_bug_is_not_folded_into_cluster_under_jitter():
    plan = [[B.STATE_SKIP]] * 3 + [[B.STATE_SKIP, B.CONSTANT_TIME_SHIFT]] * 2
    st, ids = _store(plan, jitter=150)
    assert fingerprint(st.get(ids[0])) == fingerprint(st.get(ids[3]))
    assert check_signature(st.get(ids[0])) != check_signature(st.get(ids[3]))
    labels = _batch(st, ids).assignments()
    assert [labels[i] for i in ids[3:]] == ["CONSTANT_TIME_SHIFT+STATE_SKIP"] * 2


def test_agent_run_budget_leaves_rest_unconfirmed():
    st, ids = _store([[B.STATE_SKIP], [B.BYTE_SWAP], [B.DROPPED_RESPONSE]])
    res = _batch(st, ids, max_agent_runs=1)
    assert res.agent_runs == 1
    assert sorted(res.assignments().values()).count(UNCONFIRMED) == 2


def test_unverified_agent_answer_goes_to_unconfirmed():
    st, ids = _store([[B.STATE_SKIP]] * 2)
    wrong = {"summary": "s", "hypotheses": [{"rank": 1, "cause": "c", "mechanism": "BYTE_SWAP", "confidence": 0.9}]}
    factory = lambda: ScriptedProvider([lambda t, tools: AssistantTurn(tool_calls=[ToolCall("s", SUBMIT, wrong)])] * 2)
    res = _batch(st, ids, factory)
    assert set(res.assignments().values()) == {UNCONFIRMED}
    assert res.agent_runs == 2  # nothing verified, so each test is triaged on its own


def test_ari():
    assert ari(list("aabb"), list("xxyy")) == 1.0
    assert ari(list("aabb"), list("xyxy")) < 0.01


def test_benchmark_supervisor_matches_triage_all_with_fewer_runs():
    res = anyio.run(evaluate, build_run(24, 0, 3), RulePolicyProvider, 30)
    sup, every = res["supervisor"], res["triage-every-test"]
    assert sup["label_accuracy"] == every["label_accuracy"] == 1.0 and sup["wrong_confirmed"] == 0.0
    assert sup["agent_runs_per_test"] < every["agent_runs_per_test"] / 2


def test_batch_api():
    from app.main import app

    c = TestClient(app)
    rtl, tlm, _ = generate_mechanism_pair([B.BYTE_SWAP], seed=1)
    r = c.post("/batches", json={"demo": {"tests": 8, "seed": 2}, "pairs": [{"name": "mine", "rtl_log": rtl, "tlm_log": tlm}]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scenarios"] == 9 and body["markdown"].startswith("# ")
    assert sum(cl["size"] for cl in body["clusters"]) == 9
    assert c.get(f"/batches/{body['batch_id']}").json()["batch_id"] == body["batch_id"]
    assert c.get("/batches/b_missing").status_code == 404
    assert c.post("/batches", json={}).status_code == 422
    assert c.post("/batches", json={"scenario_ids": ["s_missing"]}).status_code == 404
