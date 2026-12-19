"""
Triage endpoints: store a scenario, run the verified triage agent on it,
read the report, and record the engineer's verdict.

    GET  /examples                  traces from the simulated Verilog design (rtl/traces)
    POST /scenarios                 analyze a log pair (or a demo, or an RTL example) and keep it
    GET  /scenarios/{id}            summary of a stored scenario
    GET  /scenarios/{id}/trace      RTL and TLM side by side, row per event
    GET  /scenarios/{id}/findings   time-ordered findings
    POST /triage                    Investigator -> Verifier -> pending_review
    GET  /triage/{id}               the session, with a Markdown report
    POST /triage/{id}/verdict       accept | edit | reject (saved as a label)
    POST /batches                   cluster many log pairs (a regression run) by root cause
    GET  /batches/{id}              a batch result
"""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.parser.log_parser import LogParseError
from app.parser.mechanism_generator import BugMechanism, generate_mechanism_pair
from app.store import ScenarioNotFound, default_store
from app.tools.queries import finding_to_dict, get_aligned_trace, get_summary

router = APIRouter()

RTL_TRACES = Path(os.environ.get("TRACELENS_RTL_TRACES", Path(__file__).resolve().parents[3] / "rtl" / "traces"))


def _rtl_manifest() -> Dict[str, Any]:
    path = RTL_TRACES / "manifest.json"
    if not path.exists():
        return {"simulator": None, "traces": {}}
    return json.loads(path.read_text())


def _rtl_pair(name: str) -> tuple:
    if name not in _rtl_manifest()["traces"]:
        raise HTTPException(status_code=404, detail=f"Unknown RTL example {name!r}")
    return (RTL_TRACES / f"{name}.rtl.log").read_text(), (RTL_TRACES / f"{name}.tlm.log").read_text()


class DemoSpec(BaseModel):
    mechanisms: List[str] = Field(default_factory=list)
    seed: int = 1
    n_frames: int = 12


class ScenarioRequest(BaseModel):
    """Either a log pair (rtl_log + tlm_log) or a demo spec."""

    rtl_log: Optional[str] = None
    tlm_log: Optional[str] = None
    timing_threshold_ns: int = 100
    name: Optional[str] = None
    demo: Optional[DemoSpec] = None
    example: Optional[str] = Field(None, description="name of an RTL example from GET /examples")


class TriageRequest(BaseModel):
    scenario_id: str
    provider: Literal["openai", "anthropic", "claude", "rule-policy"] = "openai"
    model: Optional[str] = None
    max_tool_calls: int = Field(8, ge=1, le=30)
    max_rounds: int = Field(2, ge=1, le=4)
    verify: bool = True


class LogPair(BaseModel):
    name: Optional[str] = None
    rtl_log: str
    tlm_log: str


class DemoRegression(BaseModel):
    tests: int = Field(30, ge=1, le=500)
    seed: int = 7
    jitter_ns: int = Field(0, ge=0, le=1000)


class BatchRequest(BaseModel):
    """Any mix of stored scenario ids, uploaded log pairs, and a synthetic regression."""

    scenario_ids: List[str] = Field(default_factory=list)
    pairs: List[LogPair] = Field(default_factory=list)
    demo: Optional[DemoRegression] = None
    rtl_regression: bool = Field(False, description="add the regression run from the simulated Verilog design")
    timing_threshold_ns: int = 100
    provider: Literal["openai", "anthropic", "claude", "rule-policy"] = "rule-policy"
    model: Optional[str] = None
    max_agent_runs: int = Field(20, ge=1, le=200)


class VerdictRequest(BaseModel):
    verdict: Literal["accept", "edit", "reject"]
    mechanism: Optional[str] = None
    root_txn_id: Optional[str] = None
    note: Optional[str] = None


def _scenario(scenario_id: str):
    try:
        return default_store.get(scenario_id)
    except ScenarioNotFound:
        raise HTTPException(status_code=404, detail=f"Unknown scenario {scenario_id!r}")


def _session(triage_id: str):
    from agents.triage import default_triage_store

    try:
        return default_triage_store.get(triage_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown triage {triage_id!r}")


def _session_payload(session) -> Dict[str, Any]:
    from agents.triage import default_triage_store

    out = session.to_dict()
    out["markdown"] = default_triage_store.markdown(session.triage_id)
    return out


@router.get("/examples")
def list_examples() -> Dict[str, Any]:
    m = _rtl_manifest()
    names = [n for n in m["traces"] if not n.startswith("regression/")]
    return {
        "simulator": m.get("simulator"),
        "examples": [{"name": n, "model_bugs": m["traces"][n]["model_bugs"]} for n in names],
        "regression_tests": sum(1 for n in m["traces"] if n.startswith("regression/")),
    }


@router.post("/scenarios")
def create_scenario(req: ScenarioRequest) -> Dict[str, Any]:
    if req.example is not None:
        rtl, tlm = _rtl_pair(req.example)
        name = req.name or f"RTL example: {req.example}"
    elif req.demo is not None:
        try:
            mechs = [BugMechanism(m.upper()) for m in req.demo.mechanisms]
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown mechanism; choose from {[m.value for m in BugMechanism]}",
            )
        rtl, tlm, _labels = generate_mechanism_pair(mechs, n_frames=req.demo.n_frames, seed=req.demo.seed)
        name = req.name or f"demo seed={req.demo.seed}"
    elif req.rtl_log is not None and req.tlm_log is not None:
        rtl, tlm, name = req.rtl_log, req.tlm_log, req.name
    else:
        raise HTTPException(status_code=422, detail="Send rtl_log and tlm_log, or a demo spec.")
    try:
        scenario = default_store.add(rtl, tlm, req.timing_threshold_ns, name)
    except LogParseError as e:
        raise HTTPException(status_code=422, detail=f"Failed to parse log: {e}")
    return get_summary(scenario)


@router.get("/scenarios/{scenario_id}")
def read_scenario(scenario_id: str) -> Dict[str, Any]:
    return get_summary(_scenario(scenario_id))


@router.get("/scenarios/{scenario_id}/trace")
def read_trace(scenario_id: str, limit: int = 2000) -> Dict[str, Any]:
    return get_aligned_trace(_scenario(scenario_id), limit=limit)


@router.get("/scenarios/{scenario_id}/findings")
def read_findings(scenario_id: str, limit: int = 500) -> Dict[str, Any]:
    sc = _scenario(scenario_id)
    rows = [finding_to_dict(sc, tf.finding) for tf in sc.result.localization.timeline]
    return {"total": len(rows), "returned": min(len(rows), limit), "findings": rows[:limit]}


@router.post("/triage")
async def create_triage(req: TriageRequest) -> Dict[str, Any]:
    from agents.llm import make_provider
    from agents.policy import RulePolicyProvider
    from agents.triage import default_triage_store, run_triage

    _scenario(req.scenario_id)
    try:
        provider = RulePolicyProvider() if req.provider == "rule-policy" else make_provider(req.provider, req.model)
    except Exception as e:  # missing SDK or API key
        raise HTTPException(status_code=503, detail=f"Provider {req.provider!r} unavailable: {e}")
    session = await run_triage(
        req.scenario_id,
        provider,
        store=default_store,
        max_tool_calls=req.max_tool_calls,
        max_rounds=req.max_rounds,
        verify=req.verify,
    )
    default_triage_store.add(session)
    return _session_payload(session)


@router.get("/triage/{triage_id}")
def read_triage(triage_id: str) -> Dict[str, Any]:
    return _session_payload(_session(triage_id))


@router.post("/triage/{triage_id}/verdict")
def record_verdict(triage_id: str, req: VerdictRequest) -> Dict[str, Any]:
    from agents.triage import default_triage_store

    _session(triage_id)
    try:
        session = default_triage_store.record_verdict(
            triage_id, req.verdict, mechanism=req.mechanism, root_txn_id=req.root_txn_id, note=req.note
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _session_payload(session)


def _batch_payload(batch) -> Dict[str, Any]:
    from agents.batch import render_markdown

    out = batch.to_dict()
    out["markdown"] = render_markdown(batch)
    return out


@router.post("/batches")
async def create_batch(req: BatchRequest) -> Dict[str, Any]:
    from agents.batch import default_batch_store, run_batch
    from agents.llm import make_provider
    from agents.policy import RulePolicyProvider
    from agents.triage import default_triage_store

    ids = [_scenario(sid).scenario_id for sid in req.scenario_ids]
    try:
        for i, pair in enumerate(req.pairs):
            ids.append(default_store.add(pair.rtl_log, pair.tlm_log, req.timing_threshold_ns, pair.name or f"pair {i + 1}").scenario_id)
    except LogParseError as e:
        raise HTTPException(status_code=422, detail=f"Failed to parse log: {e}")
    if req.demo is not None:
        from evals.batch_eval import build_run

        for t in build_run(req.demo.tests, req.demo.jitter_ns, req.demo.seed):
            ids.append(default_store.add(t["rtl"], t["tlm"], req.timing_threshold_ns, f"{t['name']} [{t['truth']}]").scenario_id)
    if req.rtl_regression:
        reg = sorted(n for n in _rtl_manifest()["traces"] if n.startswith("regression/"))
        if not reg:
            raise HTTPException(status_code=404, detail="No RTL regression traces found")
        for n in reg:
            rtl, tlm = _rtl_pair(n)
            bugs = "+".join(sorted(_rtl_manifest()["traces"][n]["model_bugs"])) or "CLEAN"
            ids.append(default_store.add(rtl, tlm, req.timing_threshold_ns, f"{n.split('/')[-1]} [{bugs}]").scenario_id)
    if not ids:
        raise HTTPException(status_code=422, detail="Send scenario_ids, pairs, a demo spec, or rtl_regression.")

    if req.provider == "rule-policy":
        factory = RulePolicyProvider
    else:
        try:
            make_provider(req.provider, req.model)
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Provider {req.provider!r} unavailable: {e}")
        factory = lambda: make_provider(req.provider, req.model)  # noqa: E731
    batch = await run_batch(
        ids, factory, store=default_store, triage_store=default_triage_store, max_agent_runs=req.max_agent_runs
    )
    default_batch_store.add(batch)
    return _batch_payload(batch)


@router.get("/batches/{batch_id}")
def read_batch(batch_id: str) -> Dict[str, Any]:
    from agents.batch import default_batch_store

    try:
        return _batch_payload(default_batch_store.get(batch_id))
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown batch {batch_id!r}")
