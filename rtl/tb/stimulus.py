"""
Test stimulus shared by the RTL testbench and the reference model.

Each frame: configure the filter, load KEY0 (overwritten on odd frames),
read KEY0 back, send one packet (every third has a bad CRC), poll STATUS.
Transaction ids are assigned here, once, so the RTL log and the model log
use the same ids for the same transaction.
"""

import random
from dataclasses import dataclass, field
from typing import List, Optional

REG = {"CTRL": 0x0000, "FILTER_CFG": 0x0004, "STATUS": 0x0008, "IRQ_MASK": 0x000C, "KEY0": 0x0010, "KEY1": 0x0014}


@dataclass
class Op:
    kind: str  # write | read | frame
    txn: str
    addr: Optional[int] = None
    data: Optional[int] = None
    crc_ok: bool = True
    err_txn: Optional[str] = None  # id of the error response (bad-CRC frames)
    res_txn: Optional[str] = None  # id of the result frame
    frame_no: int = 0


@dataclass
class Stimulus:
    seed: int
    ops: List[Op] = field(default_factory=list)


def _word(rng: random.Random) -> int:
    while True:  # no byte palindromes, so a byte swap always changes the value
        v = rng.getrandbits(32)
        if v != int.from_bytes(v.to_bytes(4, "big")[::-1], "big"):
            return v


def build(seed: int, n_frames: int = 12) -> Stimulus:
    rng = random.Random(seed)
    stim = Stimulus(seed)
    n = 0

    def nid() -> str:
        nonlocal n
        n += 1
        return f"TXN{n:04d}"

    for f in range(n_frames):
        stim.ops.append(Op("write", nid(), REG["FILTER_CFG"], _word(rng), frame_no=f))
        stim.ops.append(Op("write", nid(), REG["KEY0"], _word(rng), frame_no=f))
        if f % 2 == 1:
            stim.ops.append(Op("write", nid(), REG["KEY0"], _word(rng), frame_no=f))
        stim.ops.append(Op("read", nid(), REG["KEY0"], frame_no=f))
        crc_ok = f % 3 != 2
        rx = nid()
        err = None if crc_ok else nid()
        stim.ops.append(Op("frame", rx, data=_word(rng), crc_ok=crc_ok, err_txn=err, res_txn=nid(), frame_no=f))
        stim.ops.append(Op("read", nid(), REG["STATUS"], frame_no=f))
    return stim
