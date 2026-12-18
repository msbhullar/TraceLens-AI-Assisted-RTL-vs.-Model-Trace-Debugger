"""
Synthetic RTL/TLM scenarios driven by realistic bug *mechanisms*.

The original generator (synthetic_generator.py) injects one symptom, such as
one changed data word. Real model bugs are causes that produce a pattern of
symptoms: a model that is late by a constant amount makes every later event
a timing mismatch; a model that byte-swaps one register corrupts every access
to it. This module generates a small packet-filter protocol with a fixed
register map, then applies one or more mechanisms to the TLM side and returns
ground-truth labels that name the cause, not just the first symptom.

Protocol per frame:
    REG_WRITE FILTER_CFG            configure the filter
    REG_WRITE KEY0 (x1 or x2)       load a key (sometimes overwritten)
    REG_READ  KEY0                  read the key back
    ANNOTATION FILTER_START
    PKT_RX    state=FILTER_ACTIVE   packet arrives, filter running
    [ANNOTATION CRC_ERROR           some frames are corrupted ...
     PKT_TX   state=ERROR]          ... and the DUT sends an error response
    PKT_TX    state=FILTER_DONE     result frame
    ANNOTATION FILTER_END
    BUS_ACCESS READ STATUS          software polls status
"""

import random
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple

from app.parser.synthetic_generator import RawEvent, _clone_events

REGISTERS: Dict[str, str] = {
    "CTRL": "0x0000",
    "FILTER_CFG": "0x0004",
    "STATUS": "0x0008",
    "IRQ_MASK": "0x000C",
    "KEY0": "0x0010",
    "KEY1": "0x0014",
}

# Normal order of filter states for one frame. A "state skip" bug jumps one ahead.
STATE_SEQUENCE = ["IDLE", "FILTER_ACTIVE", "FILTER_DONE"]


class BugMechanism(str, Enum):
    CONSTANT_TIME_SHIFT = "CONSTANT_TIME_SHIFT"  # model is late by a fixed delta from some point on
    BYTE_SWAP = "BYTE_SWAP"  # model byte-reverses data for one register
    STALE_REGISTER = "STALE_REGISTER"  # model read returns the previous write, not the latest
    STATE_SKIP = "STATE_SKIP"  # model skips FILTER_ACTIVE and reports FILTER_DONE
    DROPPED_RESPONSE = "DROPPED_RESPONSE"  # model never sends the error response after CRC_ERROR


@dataclass
class MechanismLabel:
    """Ground truth for one injected root cause."""

    mechanism: BugMechanism
    root_txn_id: str  # first transaction the bug affects
    affected_txn_ids: List[str]
    description: str
    params: Dict[str, object] = field(default_factory=dict)


def _hex32(rng: random.Random) -> str:
    # Avoid byte-palindromes so a byte swap always changes the value.
    while True:
        v = rng.getrandbits(32)
        if v != int.from_bytes(v.to_bytes(4, "big")[::-1], "big"):
            return f"0x{v:08X}"


def byte_swap_hex(value: str) -> str:
    """'0x11223344' -> '0x44332211'."""
    v = int(value, 16)
    return f"0x{int.from_bytes(v.to_bytes(4, 'big')[::-1], 'big'):08X}"


def _gen_base(n_frames: int, rng: random.Random) -> List[RawEvent]:
    events: List[RawEvent] = []
    ts = 1000
    txn = 0

    def add(etype: str, fields: dict, annotation: bool = False) -> None:
        nonlocal ts, txn
        ts += rng.randint(5, 20)
        if annotation:
            txn_id = "TXN0000"
        else:
            txn += 1
            txn_id = f"TXN{txn:04d}"
        events.append(RawEvent(ts, txn_id, etype, fields))

    for f in range(n_frames):
        add("REG_WRITE", {"addr": REGISTERS["FILTER_CFG"], "data": _hex32(rng)})
        key = _hex32(rng)
        add("REG_WRITE", {"addr": REGISTERS["KEY0"], "data": key})
        if f % 2 == 1:  # key gets overwritten before use on odd frames
            key = _hex32(rng)
            add("REG_WRITE", {"addr": REGISTERS["KEY0"], "data": key})
        add("REG_READ", {"addr": REGISTERS["KEY0"], "data": key})
        add("ANNOTATION", {"note": "FILTER_START"}, annotation=True)
        add("PKT_RX", {"data": _hex32(rng), "state": "FILTER_ACTIVE"})
        if f % 3 == 2:
            add("ANNOTATION", {"note": "CRC_ERROR"}, annotation=True)
            add("PKT_TX", {"data": "0xDEAD0000", "state": "ERROR"})
        add("PKT_TX", {"data": _hex32(rng), "state": "FILTER_DONE"})
        add("ANNOTATION", {"note": "FILTER_END"}, annotation=True)
        add("BUS_ACCESS", {"addr": REGISTERS["STATUS"], "mode": "READ", "data": _hex32(rng)})

    return events


def _start_time(events: Sequence[RawEvent], rng: random.Random) -> int:
    """A start time in the first half of the trace, leaving clean context before it."""
    txns = [e for e in events if e.event_type != "ANNOTATION"]
    lo, hi = len(txns) // 6, len(txns) // 2
    return txns[rng.randint(lo, hi)].timestamp_ns


def _apply(
    tlm: List[RawEvent], mech: BugMechanism, start_ts: int, rng: random.Random
) -> Tuple[List[RawEvent], MechanismLabel]:
    affected: List[str] = []
    params: Dict[str, object] = {"start_ns": start_ts}

    if mech == BugMechanism.CONSTANT_TIME_SHIFT:
        delta = rng.randint(150, 400)
        params["delta_ns"] = delta
        for e in tlm:
            if e.timestamp_ns >= start_ts:
                e.timestamp_ns += delta
                if e.event_type != "ANNOTATION":
                    affected.append(e.txn_id)
        desc = f"TLM runs {delta} ns late from t={start_ts}ns onward"

    elif mech == BugMechanism.BYTE_SWAP:
        addr = REGISTERS["KEY0"]
        params["addr"] = addr
        for e in tlm:
            if e.timestamp_ns >= start_ts and e.fields.get("addr") == addr:
                e.fields["data"] = byte_swap_hex(e.fields["data"])
                affected.append(e.txn_id)
        desc = f"TLM byte-swaps data for register {addr} from t={start_ts}ns onward"

    elif mech == BugMechanism.STALE_REGISTER:
        addr = REGISTERS["KEY0"]
        params["addr"] = addr
        writes: List[str] = []
        for e in tlm:
            if e.fields.get("addr") != addr:
                continue
            if e.event_type == "REG_WRITE":
                writes.append(e.fields["data"])
            elif e.event_type == "REG_READ":
                # The model's read path returns the write before the latest one.
                if e.timestamp_ns >= start_ts and len(writes) >= 2 and writes[-1] != writes[-2]:
                    e.fields["data"] = writes[-2]
                    affected.append(e.txn_id)
        desc = f"TLM read of {addr} returns the previous write instead of the latest (from t={start_ts}ns)"

    elif mech == BugMechanism.STATE_SKIP:
        params["skipped_state"] = "FILTER_ACTIVE"
        for e in tlm:
            if e.timestamp_ns >= start_ts and e.fields.get("state") == "FILTER_ACTIVE":
                e.fields["state"] = "FILTER_DONE"
                affected.append(e.txn_id)
        desc = f"TLM skips FILTER_ACTIVE and reports FILTER_DONE on packet receive (from t={start_ts}ns)"

    elif mech == BugMechanism.DROPPED_RESPONSE:
        params["after_annotation"] = "CRC_ERROR"
        kept: List[RawEvent] = []
        prev_note: Optional[str] = None
        for e in tlm:
            is_error_resp = e.event_type == "PKT_TX" and e.fields.get("state") == "ERROR"
            if is_error_resp and prev_note == "CRC_ERROR" and e.timestamp_ns >= start_ts:
                affected.append(e.txn_id)
            else:
                kept.append(e)
            prev_note = e.fields.get("note") if e.event_type == "ANNOTATION" else None
        tlm = kept
        desc = f"TLM never sends the error response after CRC_ERROR (from t={start_ts}ns)"

    else:  # pragma: no cover
        raise ValueError(f"Unhandled mechanism: {mech}")

    if not affected:
        raise ValueError(f"{mech.value} affected no transactions (start too late)")
    return tlm, MechanismLabel(mech, affected[0], affected, desc, params)


def generate_mechanism_pair(
    mechanisms: Sequence[BugMechanism] = (),
    n_frames: int = 12,
    seed: Optional[int] = None,
) -> Tuple[str, str, List[MechanismLabel]]:
    """
    Generate an RTL/TLM log pair with the given root-cause mechanisms applied
    to the TLM side. An empty list gives a clean pair.

    Returns (rtl_log_text, tlm_log_text, labels) with labels ordered by when
    each bug first shows up.
    """
    rng = random.Random(seed)
    rtl = _gen_base(n_frames, rng)
    tlm = _clone_events(rtl)
    labels: List[MechanismLabel] = []

    for mech in mechanisms:
        # Retry a few start times in case one leaves nothing to affect.
        for _ in range(10):
            try:
                candidate = _clone_events(tlm)
                candidate, label = _apply(candidate, mech, _start_time(rtl, rng), rng)
            except ValueError:
                continue
            tlm = candidate
            labels.append(label)
            break
        else:
            raise ValueError(f"Could not inject {mech.value}; try more frames")

    ts_by_txn = {e.txn_id: e.timestamp_ns for e in rtl}
    labels.sort(key=lambda l: ts_by_txn.get(l.root_txn_id, 0))

    rtl_text = "\n".join(e.to_line() for e in rtl)
    tlm_text = "\n".join(e.to_line() for e in sorted(tlm, key=lambda e: e.timestamp_ns))
    return rtl_text, tlm_text, labels
