"""
The full triage flow: Investigator -> Verifier -> (retry) -> human review.

    investigate  -> verify  -> a check failed and none passed? -> investigate
                               again with the verifier's feedback (up to max_rounds)
                -> session saved as pending_review -> engineer accepts,
                   edits or rejects -> verdict saved as a label (JSONL)
                   that later feeds the eval set.
"""

import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from agents.investigator import DEFAULT_MAX_TOOL_CALLS, investigate
from agents.llm import LLMProvider
from agents.report import render_markdown
from agents.verifier import feedback_for, verify_report
from app.store import ScenarioStore, default_store
from mcp_server import build_server

VERDICTS = ("accept", "edit", "reject")
STATUS_FOR = {"accept": "accepted", "edit": "edited", "reject": "rejected"}


@dataclass
class TriageSession:
    triage_id: str
    scenario_id: str
    provider: str
    model: str
    status: str  # pending_review | no_report | accepted | edited | rejected
    report: Optional[Dict[str, Any]]
    stopped_reason: str
    rounds: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    seconds: float
    citations: Dict[str, Any]
    top_verified: bool
    findings_explained: int
    rounds_log: List[Dict[str, Any]] = field(default_factory=list)
    verdict_note: Optional[str] = None
    final_mechanism: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


async def run_triage(
    scenario_id: str,
    provider: LLMProvider,
    store: Optional[ScenarioStore] = None,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    max_rounds: int = 2,
    verify: bool = True,
    server=None,
) -> TriageSession:
    store = store or default_store
    server = server or build_server(store)
    scenario = store.get(scenario_id)

    feedback = None
    rounds_log: List[Dict[str, Any]] = []
    totals = {"tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0}
    best = None  # (result, verification)

    for round_no in range(1, max_rounds + 1):
        res = await investigate(
            scenario_id, provider, store=store, server=server, max_tool_calls=max_tool_calls, feedback=feedback
        )
        totals["tool_calls"] += len(res.tool_calls)
        totals["input_tokens"] += res.input_tokens
        totals["output_tokens"] += res.output_tokens
        totals["seconds"] += res.seconds
        verification = verify_report(scenario, res.report) if (res.report and verify) else None
        rounds_log.append(
            {
                "round": round_no,
                "stopped_reason": res.stopped_reason,
                "top_mechanism": (res.report or {}).get("hypotheses", [{}])[0].get("mechanism"),
                "verified_any": verification["verified_any"] if verification else None,
                "error": res.error,
            }
        )
        if res.report and (best is None or (verification and verification["verified_any"])):
            best = (res, verification)
        if not verify or not res.report or verification["verified_any"]:
            break
        # Retry only when a check actually failed; feedback can't help hypotheses that have no check.
        if not any(h["verification"]["verified"] is False for h in verification["hypotheses"]):
            break
        feedback = feedback_for(verification)

    res, verification = best if best else (res, None)
    report = dict(res.report) if res.report else None
    if report and verification:
        report["hypotheses"] = verification["hypotheses"]

    return TriageSession(
        triage_id=f"t_{uuid.uuid4().hex[:8]}",
        scenario_id=scenario_id,
        provider=res.provider,
        model=res.model,
        status="pending_review" if report else "no_report",
        report=report,
        stopped_reason=res.stopped_reason,
        rounds=len(rounds_log),
        tool_calls=totals["tool_calls"],
        input_tokens=totals["input_tokens"],
        output_tokens=totals["output_tokens"],
        seconds=round(totals["seconds"], 2),
        citations=res.citations,
        top_verified=bool(verification and verification["top_verified"]),
        findings_explained=verification["findings_explained"] if verification else 0,
        rounds_log=rounds_log,
    )


class TriageStore:
    """In-memory triage sessions plus an append-only JSONL file of human verdicts."""

    def __init__(self, labels_path: Optional[Path] = None):
        self._items: Dict[str, TriageSession] = {}
        self._lock = threading.Lock()
        default = Path(__file__).resolve().parents[1] / "data" / "labels.jsonl"
        self.labels_path = labels_path or Path(os.environ.get("TRACELENS_LABELS", default))

    def add(self, session: TriageSession) -> TriageSession:
        with self._lock:
            self._items[session.triage_id] = session
        return session

    def get(self, triage_id: str) -> TriageSession:
        with self._lock:
            return self._items[triage_id]

    def record_verdict(
        self,
        triage_id: str,
        verdict: str,
        mechanism: Optional[str] = None,
        root_txn_id: Optional[str] = None,
        note: Optional[str] = None,
    ) -> TriageSession:
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}")
        session = self.get(triage_id)
        if session.report is None:
            raise ValueError("this triage produced no report to review")
        top = session.report["hypotheses"][0]
        if verdict == "edit" and not (mechanism or root_txn_id):
            raise ValueError("an edit needs a mechanism or root_txn_id")
        session.status = STATUS_FOR[verdict]
        session.verdict_note = note
        session.final_mechanism = (
            None if verdict == "reject" else (mechanism or top.get("mechanism"))
        )
        label = {
            "triage_id": triage_id,
            "scenario_id": session.scenario_id,
            "verdict": verdict,
            "agent_mechanism": top.get("mechanism"),
            "agent_root_txn_id": top.get("root_txn_id"),
            "final_mechanism": session.final_mechanism,
            "final_root_txn_id": None if verdict == "reject" else (root_txn_id or top.get("root_txn_id")),
            "top_verified": session.top_verified,
            "note": note,
            "provider": session.provider,
            "model": session.model,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        self.labels_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self.labels_path.open("a") as f:
            f.write(json.dumps(label) + "\n")
        return session

    def markdown(self, triage_id: str, store: Optional[ScenarioStore] = None) -> str:
        session = self.get(triage_id)
        scenario = (store or default_store).get(session.scenario_id)
        return render_markdown(scenario, session.to_dict())


default_triage_store = TriageStore()
