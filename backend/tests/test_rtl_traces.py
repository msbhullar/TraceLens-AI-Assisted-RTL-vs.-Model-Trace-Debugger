"""
TraceLens on the committed traces from the simulated Verilog design
(rtl/traces, written by rtl/run.py). No simulator needed.
"""

from pathlib import Path

import anyio
import pytest

from agents.policy import RulePolicyProvider
from app.alignment.aligner import AlignedPair, AlignmentResult
from app.detection.detector import _detect_ordering_mismatches
from app.models.events import EventType, TraceEvent, TraceSource
from evals.rtl_eval import DEFAULT_TRACES, evaluate

pytestmark = pytest.mark.skipif(not (DEFAULT_TRACES / "manifest.json").exists(), reason="no RTL traces")


def test_every_real_trace_case_is_diagnosed_correctly():
    r = anyio.run(evaluate, DEFAULT_TRACES, RulePolicyProvider, 20)
    assert len(r["examples"]) == 7
    wrong = [(e["case"], e["verdict"]) for e in r["examples"] if not e["correct"]]
    assert not wrong
    assert all(e["explained"] == e["total_findings"] for e in r["examples"])
    b = r["batch"]
    assert b["tests"] == 24 and b["label_accuracy"] == 1.0 and b["wrong_confirmed"] == 0.0
    assert b["agent_runs"] < b["tests"] / 2


def test_clean_rtl_trace_has_no_findings():
    from app.pipeline import run_pipeline

    res = run_pipeline((DEFAULT_TRACES / "clean.rtl.log").read_text(), (DEFAULT_TRACES / "clean.tlm.log").read_text())
    assert res.findings == []


def _ev(src, t, txn):
    return TraceEvent(timestamp_ns=t, txn_id=txn, event_type=EventType.REG_WRITE, source=src, addr="0x0010", data="0x1")


def _pair(i_rtl, i_tlm, t_rtl, t_tlm, txn):
    return AlignedPair(_ev(TraceSource.RTL, t_rtl, txn), _ev(TraceSource.TLM, t_tlm, txn), i_rtl, i_tlm)


def test_ordering_tolerance():
    # TLM timestamps reversed by 30 ns (within a 100 ns threshold): loosely timed model, not reported
    close = AlignmentResult(aligned=[_pair(0, 1, 100, 160, "A"), _pair(1, 0, 110, 130, "B")])
    assert _detect_ordering_mismatches(close, 100) == []
    # reversed by 300 ns: reported
    far = AlignmentResult(aligned=[_pair(0, 1, 100, 460, "A"), _pair(1, 0, 110, 160, "B")])
    assert len(_detect_ordering_mismatches(far, 100)) == 1
    # log order swapped while timestamps still follow RTL order: always reported
    log_swap = AlignmentResult(aligned=[_pair(0, 1, 100, 100, "A"), _pair(1, 0, 110, 110, "B")])
    assert len(_detect_ordering_mismatches(log_swap, 100)) == 1
