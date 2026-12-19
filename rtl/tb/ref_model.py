"""
Loosely timed Python reference model of pkt_filter (the "TLM" side).

It sees the same stimulus as the RTL and is synchronised at transaction
boundaries: each transaction starts at the time the testbench issued it and
the model adds its own latency estimate. Its estimate of the filter latency
is a fixed 4 cycles while the RTL takes 2 + FILTER_CFG[1:0] cycles, so the
two traces differ by a few tens of nanoseconds even with no bug, as real
TLM models do.

Model bugs (the kind found in real TLM models) can be switched on by name:
  BYTE_SWAP            KEY0 read path returns the value byte-reversed (endianness)
  STALE_REGISTER       KEY0 has a one-deep write buffer: after two writes with no
                       read in between, a read returns the older value
  STATE_SKIP           model reports FILTER_DONE on packet arrival (skips FILTER_ACTIVE)
  DROPPED_RESPONSE     model never sends the error response for a bad CRC
  CONSTANT_TIME_SHIFT  model adds a fixed extra delay to everything from one frame on
"""

from typing import Iterable, Optional

from stimulus import REG
from tracelog import Trace

CLK_NS = 10
MODEL_FILTER_CYCLES = 4
BUGS = {"BYTE_SWAP", "STALE_REGISTER", "STATE_SKIP", "DROPPED_RESPONSE", "CONSTANT_TIME_SHIFT"}


def byte_swap(v: int) -> int:
    return int.from_bytes(v.to_bytes(4, "big")[::-1], "big")


class RefModel:
    def __init__(self, bugs: Iterable[str] = (), shift_from_frame: int = 4, shift_ns: int = 300):
        self.bugs = set(bugs)
        unknown = self.bugs - BUGS
        if unknown:
            raise ValueError(f"unknown model bugs {sorted(unknown)}; choose from {sorted(BUGS)}")
        self.shift_from_frame = shift_from_frame
        self.shift_ns = shift_ns
        self.trace = Trace(f"TLM reference model, bugs={sorted(self.bugs) or 'none'}")
        self.regs = {a: 0 for a in REG.values()}
        self.key0_writes_since_read: list = []
        self.frames_ok = 0
        self.frames_err = 0
        self.frame_no = 0

    def _t(self, t_ns: int) -> int:
        if "CONSTANT_TIME_SHIFT" in self.bugs and self.frame_no >= self.shift_from_frame:
            return t_ns + self.shift_ns
        return t_ns

    def set_frame(self, frame_no: int) -> None:
        self.frame_no = frame_no

    def write(self, t_req: int, txn: str, addr: int, data: int) -> None:
        self.regs[addr] = data
        if addr == REG["KEY0"]:
            self.key0_writes_since_read.append(data)
        self.trace.add(self._t(t_req + CLK_NS), txn, "REG_WRITE", addr=addr, data=data)

    def read(self, t_req: int, txn: str, addr: int) -> None:
        if addr == REG["STATUS"]:
            value = (self.frames_ok << 16) | self.frames_err
            self.trace.add(self._t(t_req + CLK_NS), txn, "BUS_ACCESS", addr=addr, mode="READ", data=value)
            return
        value = self.regs.get(addr, 0xBAD00000)
        if addr == REG["KEY0"]:
            if "STALE_REGISTER" in self.bugs and len(self.key0_writes_since_read) >= 2:
                value = self.key0_writes_since_read[-2]
            if "BYTE_SWAP" in self.bugs:
                value = byte_swap(value)
            self.key0_writes_since_read = []
        self.trace.add(self._t(t_req + CLK_NS), txn, "REG_READ", addr=addr, data=value)

    def frame(self, t_req: int, rx_txn: str, data: int, crc_ok: bool, err_txn: Optional[str], res_txn: str) -> None:
        t_accept = t_req + CLK_NS
        self.trace.add(self._t(t_req), "TXN0000", "ANNOTATION", note="FILTER_START")
        state = "FILTER_DONE" if "STATE_SKIP" in self.bugs else "FILTER_ACTIVE"
        self.trace.add(self._t(t_accept), rx_txn, "PKT_RX", data=data, state=state)
        t = t_accept + MODEL_FILTER_CYCLES * CLK_NS
        if not crc_ok:
            self.trace.add(self._t(t - CLK_NS), "TXN0000", "ANNOTATION", note="CRC_ERROR")
            self.frames_err += 1
            if "DROPPED_RESPONSE" not in self.bugs:
                t += CLK_NS
                self.trace.add(self._t(t), err_txn, "PKT_TX", data=0xDEAD0000, state="ERROR")
        else:
            self.frames_ok += 1
        t += CLK_NS
        self.trace.add(self._t(t), res_txn, "PKT_TX", data=data ^ self.regs[REG["FILTER_CFG"]], state="FILTER_DONE")
        self.trace.add(self._t(t), "TXN0000", "ANNOTATION", note="FILTER_END")
