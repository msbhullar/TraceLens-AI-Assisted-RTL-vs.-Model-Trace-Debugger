"""
Read-only queries over one analyzed scenario.

Every function takes a Scenario and returns small, JSON-serializable dicts:
focused windows of the trace rather than whole logs, so an agent (or a
person) can investigate cheaply. These are the functions the MCP server
exposes as tools in M3.
"""

from collections import Counter
from typing import Dict, List, Optional

from app.detection.detector import Finding
from app.models import TraceEvent
from app.store import Scenario

MAX_ITEMS = 50  # hard cap on list results, to keep tool output small


def _type_value(v) -> Optional[str]:
    if v is None:
        return None
    return v.value if hasattr(v, "value") else str(v)


def event_to_dict(ev: TraceEvent) -> Dict[str, object]:
    d: Dict[str, object] = {
        "source": _type_value(ev.source),
        "line_no": ev.line_no,
        "t_ns": ev.timestamp_ns,
        "txn_id": ev.txn_id,
        "event_type": _type_value(ev.event_type),
    }
    for key in ("addr", "data", "mode", "state", "note"):
        value = getattr(ev, key)
        if value is not None:
            d[key] = _type_value(value)
    return d


def _finding_timestamps(scenario: Scenario) -> Dict[int, float]:
    return {id(tf.finding): tf.timestamp_ns for tf in scenario.result.localization.timeline}


def finding_to_dict(scenario: Scenario, finding: Finding) -> Dict[str, object]:
    ts = _finding_timestamps(scenario).get(id(finding))
    return {
        "mismatch_type": _type_value(finding.mismatch_type),
        "txn_ids": list(finding.txn_ids),
        "description": finding.description,
        "t_ns": None if ts is None or ts == float("inf") else int(ts),
    }


def _events_by_txn(events: List[TraceEvent], txn_id: str) -> List[TraceEvent]:
    return [e for e in events if e.txn_id == txn_id and not e.is_annotation()]


def get_summary(scenario: Scenario) -> Dict[str, object]:
    """Counts per mismatch type, first divergence and the time range of both traces."""
    r = scenario.result
    counts = Counter(_type_value(f.mismatch_type) for f in r.findings)
    fd = r.localization.first_divergence
    all_ts = [e.timestamp_ns for e in r.rtl_events + r.tlm_events]
    return {
        "scenario_id": scenario.scenario_id,
        "name": scenario.name,
        "rtl_events": len(r.rtl_events),
        "tlm_events": len(r.tlm_events),
        "time_range_ns": [min(all_ts), max(all_ts)] if all_ts else None,
        "timing_threshold_ns": r.timing_threshold_ns,
        "total_findings": len(r.findings),
        "findings_by_type": dict(sorted(counts.items())),
        "first_divergence": finding_to_dict(scenario, fd.finding) if fd else None,
    }


def get_first_divergence(scenario: Scenario) -> Dict[str, object]:
    """The earliest finding plus the RTL and TLM events it refers to."""
    r = scenario.result
    fd = r.localization.first_divergence
    if fd is None:
        return {"first_divergence": None, "message": "RTL and TLM traces match."}
    txns = fd.finding.txn_ids
    return {
        "first_divergence": finding_to_dict(scenario, fd.finding),
        "rtl": [event_to_dict(e) for t in txns for e in _events_by_txn(r.rtl_events, t)],
        "tlm": [event_to_dict(e) for t in txns for e in _events_by_txn(r.tlm_events, t)],
    }


def list_findings(
    scenario: Scenario,
    mismatch_type: Optional[str] = None,
    t_from: Optional[int] = None,
    t_to: Optional[int] = None,
    limit: int = 20,
) -> Dict[str, object]:
    """Time-ordered findings, optionally filtered by type and time window."""
    limit = max(1, min(limit, MAX_ITEMS))
    rows = []
    for tf in scenario.result.localization.timeline:
        if mismatch_type and _type_value(tf.finding.mismatch_type) != mismatch_type:
            continue
        if t_from is not None and tf.timestamp_ns < t_from:
            continue
        if t_to is not None and tf.timestamp_ns > t_to:
            continue
        rows.append(finding_to_dict(scenario, tf.finding))
    return {"total": len(rows), "returned": min(len(rows), limit), "findings": rows[:limit]}


def _window(events: List[TraceEvent], center: int, radius: int) -> List[Dict[str, object]]:
    lo, hi = max(0, center - radius), min(len(events), center + radius + 1)
    return [event_to_dict(e) for e in events[lo:hi]]


def _nearest_index(events: List[TraceEvent], t_ns: int) -> int:
    if not events:
        return 0
    return min(range(len(events)), key=lambda i: abs(events[i].timestamp_ns - t_ns))


def get_window(scenario: Scenario, txn_id: str, radius: int = 3) -> Dict[str, object]:
    """
    RTL and TLM events around one transaction, annotations included. If the
    transaction is missing on one side, that side is centered on the nearest
    timestamp instead.
    """
    radius = max(0, min(radius, 10))
    r = scenario.result
    rtl_idx = next((i for i, e in enumerate(r.rtl_events) if e.txn_id == txn_id), None)
    tlm_idx = next((i for i, e in enumerate(r.tlm_events) if e.txn_id == txn_id), None)
    if rtl_idx is None and tlm_idx is None:
        return {"error": f"txn_id {txn_id} not found in either trace"}
    anchor_t = (r.rtl_events[rtl_idx] if rtl_idx is not None else r.tlm_events[tlm_idx]).timestamp_ns
    if rtl_idx is None:
        rtl_idx = _nearest_index(r.rtl_events, anchor_t)
    if tlm_idx is None:
        tlm_idx = _nearest_index(r.tlm_events, anchor_t)
    return {
        "txn_id": txn_id,
        "in_rtl": any(e.txn_id == txn_id for e in r.rtl_events),
        "in_tlm": any(e.txn_id == txn_id for e in r.tlm_events),
        "rtl": _window(r.rtl_events, rtl_idx, radius),
        "tlm": _window(r.tlm_events, tlm_idx, radius),
    }


def get_register_history(
    scenario: Scenario, addr: str, until_t: Optional[int] = None
) -> Dict[str, object]:
    """Every access to one address in both traces, oldest first."""
    addr = addr.lower()
    r = scenario.result

    def pick(events: List[TraceEvent]) -> List[Dict[str, object]]:
        rows = [
            event_to_dict(e)
            for e in events
            if e.addr == addr and (until_t is None or e.timestamp_ns <= until_t)
        ]
        return rows[-MAX_ITEMS:]

    return {"addr": addr, "rtl": pick(r.rtl_events), "tlm": pick(r.tlm_events)}


def get_state_trace(
    scenario: Scenario, t_from: Optional[int] = None, t_to: Optional[int] = None
) -> Dict[str, object]:
    """Protocol state carried by each event, in both traces, within a time window."""
    r = scenario.result

    def pick(events: List[TraceEvent]) -> List[Dict[str, object]]:
        rows = [
            {"t_ns": e.timestamp_ns, "txn_id": e.txn_id, "line_no": e.line_no, "state": _type_value(e.state)}
            for e in events
            if e.state is not None
            and (t_from is None or e.timestamp_ns >= t_from)
            and (t_to is None or e.timestamp_ns <= t_to)
        ]
        return rows[:MAX_ITEMS]

    return {"rtl": pick(r.rtl_events), "tlm": pick(r.tlm_events)}


COMPARABLE_FIELDS = ("timestamp_ns", "addr", "data", "mode", "state", "event_type")


def compare_field(scenario: Scenario, txn_id: str, field: str) -> Dict[str, object]:
    """Exact RTL vs TLM value of one field of one transaction."""
    if field not in COMPARABLE_FIELDS:
        return {"error": f"field must be one of {list(COMPARABLE_FIELDS)}"}
    r = scenario.result
    rtl = _events_by_txn(r.rtl_events, txn_id)
    tlm = _events_by_txn(r.tlm_events, txn_id)
    rtl_v = _type_value(getattr(rtl[0], field)) if rtl else None
    tlm_v = _type_value(getattr(tlm[0], field)) if tlm else None
    return {
        "txn_id": txn_id,
        "field": field,
        "rtl": rtl_v,
        "tlm": tlm_v,
        "in_rtl": bool(rtl),
        "in_tlm": bool(tlm),
        "equal": bool(rtl) and bool(tlm) and rtl_v == tlm_v,
    }


def get_aligned_trace(scenario: Scenario, limit: int = 2000) -> Dict[str, object]:
    """
    RTL and TLM events paired row by row for a side-by-side view, in RTL time
    order. Unmatched events and annotations get a row with one side empty.
    Each row lists the mismatch types reported for its transaction.
    """
    r = scenario.result
    a = r.alignment
    types_by_txn: Dict[str, List[str]] = {}
    for f in r.findings:
        for t in f.txn_ids:
            types_by_txn.setdefault(t, [])
            mt = _type_value(f.mismatch_type)
            if mt not in types_by_txn[t]:
                types_by_txn[t].append(mt)

    rows: List[Dict[str, object]] = []

    def add(rtl: Optional[TraceEvent], tlm: Optional[TraceEvent], kind: str) -> None:
        ev = rtl or tlm
        rows.append(
            {
                "kind": kind,
                "t_ns": ev.timestamp_ns,
                "txn_id": ev.txn_id,
                "rtl": event_to_dict(rtl) if rtl else None,
                "tlm": event_to_dict(tlm) if tlm else None,
                "mismatches": types_by_txn.get(ev.txn_id, []) if kind != "annotation" else [],
            }
        )

    for p in a.aligned:
        add(p.rtl_event, p.tlm_event, "pair")
    for e in a.missing_in_tlm:
        add(e, None, "rtl_only")
    for e in a.extra_in_tlm:
        add(None, e, "tlm_only")
    # annotations present in both logs at the same time share a row
    tlm_ann = {(e.timestamp_ns, e.txn_id, e.note): e for e in a.tlm_annotations}
    for e in a.rtl_annotations:
        add(e, tlm_ann.pop((e.timestamp_ns, e.txn_id, e.note), None), "annotation")
    for e in tlm_ann.values():
        add(None, e, "annotation")
    rows.sort(key=lambda row: (row["t_ns"], (row["rtl"] or row["tlm"])["line_no"] or 0))
    limit = max(1, min(limit, 5000))
    return {"total": len(rows), "returned": min(len(rows), limit), "rows": rows[:limit]}
