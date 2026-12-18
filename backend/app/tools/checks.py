"""
Deterministic root-cause checks.

Each check tests one concrete bug mechanism against an analyzed scenario and
returns pass/fail with evidence. An agent (M4) proposes which mechanism it
believes in; the verifier (M5) runs the matching check here. The LLM
proposes, the code decides.

Every check returns:
    {
      "check": name,
      "passed": bool,
      "summary": one-line human-readable result,
      "explains": txn_ids of the findings this mechanism accounts for,
      "evidence": up to 5 concrete RTL/TLM comparisons,
      "details": mechanism parameters that were inferred (delta, addr, state, ...)
    }
"""

from statistics import median
from typing import Callable, Dict, List, Optional

from app.alignment.aligner import AlignedPair
from app.models import EventType, TraceEvent
from app.store import Scenario
from app.tools.queries import event_to_dict

STATE_SEQUENCE = ["IDLE", "FILTER_ACTIVE", "FILTER_DONE"]
MAX_EVIDENCE = 5


def _v(x) -> Optional[str]:
    if x is None:
        return None
    return x.value if hasattr(x, "value") else str(x)


def _result(
    name: str,
    passed: bool,
    summary: str,
    explains: Optional[List[str]] = None,
    evidence: Optional[List[Dict[str, object]]] = None,
    details: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    return {
        "check": name,
        "passed": passed,
        "summary": summary,
        "explains": explains or [],
        "evidence": (evidence or [])[:MAX_EVIDENCE],
        "details": details or {},
    }


def _pair_evidence(pair: AlignedPair, **extra) -> Dict[str, object]:
    d: Dict[str, object] = {"rtl": event_to_dict(pair.rtl_event), "tlm": event_to_dict(pair.tlm_event)}
    d.update(extra)
    return d


def _pairs(scenario: Scenario) -> List[AlignedPair]:
    return sorted(scenario.result.alignment.aligned, key=lambda p: p.rtl_index)


def byte_swap_hex(value: str) -> str:
    v = int(value, 16)
    return f"0x{int.from_bytes(v.to_bytes(4, 'big')[::-1], 'big'):08x}"


# --------------------------------------------------------------------------- #


def constant_time_shift(
    scenario: Scenario, tolerance_ns: int = 80, min_events: int = 3
) -> Dict[str, object]:
    """
    Is the TLM offset by one constant delta from some point on?

    Finds the single change point that best splits the (TLM - RTL) delays
    into two flat segments (least absolute deviation from each segment's
    median), then requires the step between them to exceed the timing
    threshold and the delays on each side to be consistent within
    tolerance_ns.
    """
    name = "constant_time_shift"
    pairs = _pairs(scenario)
    deltas = [p.tlm_event.timestamp_ns - p.rtl_event.timestamp_ns for p in pairs]
    threshold = scenario.result.timing_threshold_ns
    if len(deltas) < min_events + 1:
        return _result(name, False, "Not enough aligned transactions to test for a time shift.")

    def cost(seg: List[int]) -> float:
        m = median(seg)
        return sum(abs(d - m) for d in seg)

    best_s, best_cost = None, float("inf")
    for s in range(1, len(deltas) - min_events + 1):
        c = cost(deltas[:s]) + cost(deltas[s:])
        if c < best_cost:
            best_s, best_cost = s, c
    best_shift = median(deltas[best_s:]) - median(deltas[:best_s]) if best_s else 0.0

    if best_s is None or abs(best_shift) < threshold:
        return _result(
            name,
            False,
            f"No step in TLM delay larger than the {threshold} ns timing threshold.",
            details={"max_step_ns": int(best_shift)},
        )

    pre, post = deltas[:best_s], deltas[best_s:]
    m_pre, m_post = median(pre), median(post)
    pre_ok = sum(abs(d - m_pre) <= tolerance_ns for d in pre) / len(pre)
    post_ok = sum(abs(d - m_post) <= tolerance_ns for d in post) / len(post)
    passed = pre_ok >= 0.8 and post_ok >= 0.8

    start = pairs[best_s]
    shifted_txns = {p.rtl_event.txn_id for p in pairs[best_s:]}
    explains = [
        f.txn_ids[0]
        for f in scenario.result.findings
        if _v(f.mismatch_type) == "TIMING_MISMATCH" and f.txn_ids[0] in shifted_txns
    ]
    details = {
        "start_txn_id": start.rtl_event.txn_id,
        "start_t_ns": start.rtl_event.timestamp_ns,
        "delta_ns": int(best_shift),
        "events_after_start": len(post),
        "consistency_before": round(pre_ok, 2),
        "consistency_after": round(post_ok, 2),
    }
    evidence = [
        _pair_evidence(p, delay_ns=p.tlm_event.timestamp_ns - p.rtl_event.timestamp_ns)
        for p in pairs[max(0, best_s - 1) : best_s + 4]
    ]
    if passed:
        summary = (
            f"TLM is consistently {int(best_shift)} ns late from {start.rtl_event.txn_id} "
            f"(t={start.rtl_event.timestamp_ns}ns) onward, across {len(post)} transactions."
        )
    else:
        summary = (
            f"Delay steps by {int(best_shift)} ns at {start.rtl_event.txn_id}, but delays are not "
            f"consistent enough to be one constant shift."
        )
    return _result(name, passed, summary, explains, evidence, details)


def byte_swap(scenario: Scenario, addr: Optional[str] = None) -> Dict[str, object]:
    """Are the TLM data mismatches the RTL value with its bytes reversed?"""
    name = "byte_swap"
    addr = addr.lower() if addr else None
    mismatches = [
        p
        for p in _pairs(scenario)
        if p.rtl_event.addr == p.tlm_event.addr
        and p.rtl_event.data
        and p.tlm_event.data
        and p.rtl_event.data != p.tlm_event.data
        and (addr is None or p.rtl_event.addr == addr)
    ]
    if not mismatches:
        return _result(name, False, "No data mismatches to test.")

    by_addr: Dict[Optional[str], List[AlignedPair]] = {}
    for p in mismatches:
        by_addr.setdefault(p.rtl_event.addr, []).append(p)

    swapped_addrs = [
        a
        for a, ps in by_addr.items()
        if all(byte_swap_hex(p.rtl_event.data) == p.tlm_event.data.lower() for p in ps)
    ]
    if not swapped_addrs:
        return _result(
            name,
            False,
            "Data mismatches are not byte swaps of the RTL value.",
            evidence=[_pair_evidence(p) for p in mismatches],
        )
    explained = [p for a in swapped_addrs for p in by_addr[a]]
    where = "packet data" if swapped_addrs == [None] else ", ".join(a for a in swapped_addrs if a)
    return _result(
        name,
        True,
        f"All {len(explained)} data mismatches at {where} are byte-reversed RTL values.",
        [p.rtl_event.txn_id for p in explained],
        [_pair_evidence(p, expected_if_swapped=byte_swap_hex(p.rtl_event.data)) for p in explained],
        {"addrs": swapped_addrs, "mismatches": len(explained)},
    )


def stale_register(scenario: Scenario, addr: Optional[str] = None) -> Dict[str, object]:
    """Do mismatched TLM register reads return an older write instead of the latest one?"""
    name = "stale_register"
    addr = addr.lower() if addr else None
    rtl_events = scenario.result.rtl_events
    bad_reads = [
        p
        for p in _pairs(scenario)
        if p.rtl_event.event_type == EventType.REG_READ.value
        and p.rtl_event.addr == p.tlm_event.addr
        and p.rtl_event.data != p.tlm_event.data
        and (addr is None or p.rtl_event.addr == addr)
    ]
    if not bad_reads:
        return _result(name, False, "No mismatched register reads to test.")

    stale, not_stale = [], []
    for p in bad_reads:
        writes = [
            e.data
            for e in rtl_events
            if e.event_type == EventType.REG_WRITE.value
            and e.addr == p.rtl_event.addr
            and e.timestamp_ns < p.rtl_event.timestamp_ns
        ]
        older = writes[:-1]
        if p.tlm_event.data in older:
            writes_back = len(writes) - 1 - max(i for i, w in enumerate(writes) if w == p.tlm_event.data)
            stale.append((p, writes_back))
        else:
            not_stale.append(p)

    if not stale or not_stale:
        return _result(
            name,
            False,
            f"{len(not_stale)} of {len(bad_reads)} mismatched reads do not match any earlier write.",
            evidence=[_pair_evidence(p) for p in not_stale],
        )
    addrs = sorted({p.rtl_event.addr for p, _ in stale})
    depth = max(set(d for _, d in stale), key=[d for _, d in stale].count)
    return _result(
        name,
        True,
        f"All {len(stale)} mismatched reads of {', '.join(addrs)} return the value from "
        f"{depth} write(s) before the latest.",
        [p.rtl_event.txn_id for p, _ in stale],
        [_pair_evidence(p, writes_back=d) for p, d in stale],
        {"addrs": addrs, "writes_back": depth, "reads": len(stale)},
    )


def state_skip(scenario: Scenario) -> Dict[str, object]:
    """Does the TLM report the *next* protocol state where RTL is still in the current one?"""
    name = "state_skip"
    mismatches = [p for p in _pairs(scenario) if p.rtl_event.state != p.tlm_event.state]
    if not mismatches:
        return _result(name, False, "No state mismatches to test.")

    def is_skip(p: AlignedPair) -> bool:
        r, t = _v(p.rtl_event.state), _v(p.tlm_event.state)
        return (
            r in STATE_SEQUENCE
            and t in STATE_SEQUENCE
            and STATE_SEQUENCE.index(t) == STATE_SEQUENCE.index(r) + 1
        )

    skips = [p for p in mismatches if is_skip(p)]
    if len(skips) != len(mismatches):
        others = [p for p in mismatches if not is_skip(p)]
        return _result(
            name,
            False,
            f"{len(others)} of {len(mismatches)} state mismatches are not a one-step skip.",
            evidence=[_pair_evidence(p) for p in others],
        )
    skipped = sorted({_v(p.rtl_event.state) for p in skips})
    return _result(
        name,
        True,
        f"In all {len(skips)} state mismatches TLM skips {', '.join(skipped)} and reports the next state.",
        [p.rtl_event.txn_id for p in skips],
        [_pair_evidence(p) for p in skips],
        {"skipped_states": skipped, "mismatches": len(skips)},
    )


def missing_after_annotation(
    scenario: Scenario, annotation: Optional[str] = None, lookback: int = 2
) -> Dict[str, object]:
    """Is every transaction missing from TLM preceded in RTL by the same annotation?"""
    name = "missing_after_annotation"
    missing = scenario.result.alignment.missing_in_tlm
    if not missing:
        return _result(name, False, "No transactions are missing from TLM.")

    rtl = scenario.result.rtl_events
    index_of = {id(e): i for i, e in enumerate(rtl)}

    def preceding_note(ev: TraceEvent) -> Optional[str]:
        i = index_of.get(id(ev))
        if i is None:
            return None
        for prev in reversed(rtl[max(0, i - lookback) : i]):
            if prev.is_annotation():
                return prev.note
        return None

    notes = [preceding_note(e) for e in missing]
    target = annotation or (notes[0] if notes[0] else None)
    if target is None or any(n != target for n in notes):
        return _result(
            name,
            False,
            "Missing transactions do not all follow the same annotation.",
            evidence=[{"rtl": event_to_dict(e), "preceding_annotation": n} for e, n in zip(missing, notes)],
            details={"preceding_annotations": notes},
        )
    types = sorted({_v(e.event_type) for e in missing})
    return _result(
        name,
        True,
        f"All {len(missing)} missing TLM transactions ({', '.join(types)}) come right after a "
        f"{target} annotation in RTL.",
        [e.txn_id for e in missing],
        [{"rtl": event_to_dict(e), "preceding_annotation": target} for e in missing],
        {"annotation": target, "missing": len(missing), "event_types": types},
    )


CHECKS: Dict[str, Callable[..., Dict[str, object]]] = {
    "constant_time_shift": constant_time_shift,
    "byte_swap": byte_swap,
    "stale_register": stale_register,
    "state_skip": state_skip,
    "missing_after_annotation": missing_after_annotation,
}


def run_check(scenario: Scenario, check: str, **args) -> Dict[str, object]:
    """Run a named check. Unknown checks or bad arguments return an error dict, never raise."""
    fn = CHECKS.get(check)
    if fn is None:
        return {"check": check, "error": f"unknown check; available: {sorted(CHECKS)}"}
    try:
        return fn(scenario, **args)
    except TypeError as e:
        return {"check": check, "error": f"bad arguments: {e}"}
