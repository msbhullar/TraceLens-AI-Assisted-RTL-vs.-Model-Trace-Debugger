"""
cocotb testbench for pkt_filter.

Drives the stimulus into the RTL, records what the RTL actually did as the
RTL log, feeds the same stimulus to the Python reference model for the TLM
log, and writes both in the TraceLens format.

Environment:
  TL_SEED    stimulus seed (default 1)
  TL_FRAMES  frames per test (default 12)
  TL_BUGS    comma-separated reference-model bugs (default none)
  TL_OUT     output path stem; writes <stem>.rtl.log and <stem>.tlm.log
"""

import os
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Event, FallingEdge, ReadOnly, RisingEdge
from cocotb.utils import get_sim_time

from ref_model import RefModel
from stimulus import REG, build
from tracelog import Trace

STATE = {0: "IDLE", 1: "FILTER_ACTIVE", 2: "FILTER_DONE", 3: "ERROR"}


def now() -> int:
    return int(get_sim_time(unit="ns"))


@cocotb.test()
async def run_stimulus(dut):
    seed = int(os.environ.get("TL_SEED", "1"))
    frames = int(os.environ.get("TL_FRAMES", "12"))
    bugs = [b for b in os.environ.get("TL_BUGS", "").split(",") if b]
    out = Path(os.environ.get("TL_OUT", "trace"))

    stim = build(seed, frames)
    model = RefModel(bugs)
    rtl = Trace(f"RTL pkt_filter (Verilog), seed={seed}")

    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for sig in (dut.bus_valid, dut.bus_write, dut.bus_addr, dut.bus_wdata, dut.rx_valid, dut.rx_data):
        sig.value = 0
    dut.rx_crc_ok.value = 1
    dut.rst_n.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1

    current = {}
    frame_done = Event()

    async def monitor():
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            t = now()
            if int(dut.crc_err.value):
                rtl.add(t, "TXN0000", "ANNOTATION", note="CRC_ERROR")
            if int(dut.tx_valid.value):
                state = STATE[int(dut.tx_state.value)]
                txn = current["err"] if state == "ERROR" else current["res"]
                rtl.add(t, txn, "PKT_TX", data=int(dut.tx_data.value), state=state)
                if state == "FILTER_DONE":
                    rtl.add(t, "TXN0000", "ANNOTATION", note="FILTER_END")
                    frame_done.set()

    cocotb.start_soon(monitor())

    async def bus(write: bool, addr: int, data: int = 0) -> int:
        await FallingEdge(dut.clk)
        t_req = now()
        dut.bus_valid.value = 1
        dut.bus_write.value = int(write)
        dut.bus_addr.value = addr
        dut.bus_wdata.value = data
        await FallingEdge(dut.clk)
        dut.bus_valid.value = 0
        assert int(dut.bus_ready.value) == 1
        return t_req, int(dut.bus_rdata.value)

    for op in stim.ops:
        model.set_frame(op.frame_no)
        if op.kind == "write":
            t_req, _ = await bus(True, op.addr, op.data)
            rtl.add(t_req + 5, op.txn, "REG_WRITE", addr=op.addr, data=op.data)
            model.write(t_req, op.txn, op.addr, op.data)
        elif op.kind == "read":
            t_req, value = await bus(False, op.addr)
            if op.addr == REG["STATUS"]:
                rtl.add(t_req + 5, op.txn, "BUS_ACCESS", addr=op.addr, mode="READ", data=value)
            else:
                rtl.add(t_req + 5, op.txn, "REG_READ", addr=op.addr, data=value)
            model.read(t_req, op.txn, op.addr)
        else:  # frame
            await FallingEdge(dut.clk)
            while not int(dut.rx_ready.value):
                await FallingEdge(dut.clk)
            t_req = now()
            current.update(err=op.err_txn, res=op.res_txn)
            frame_done.clear()
            rtl.add(t_req, "TXN0000", "ANNOTATION", note="FILTER_START")
            dut.rx_valid.value = 1
            dut.rx_data.value = op.data
            dut.rx_crc_ok.value = int(op.crc_ok)
            await FallingEdge(dut.clk)
            dut.rx_valid.value = 0
            rtl.add(t_req + 5, op.txn, "PKT_RX", data=op.data, state=STATE[int(dut.state.value)])
            model.frame(t_req, op.txn, op.data, op.crc_ok, op.err_txn, op.res_txn)
            await frame_done.wait()

    for _ in range(3):
        await RisingEdge(dut.clk)
    rtl.write(out.with_name(out.name + ".rtl.log"))
    model.trace.write(out.with_name(out.name + ".tlm.log"))
    dut._log.info("wrote %s.{rtl,tlm}.log (%d ops, bugs=%s)", out, len(stim.ops), bugs or "none")
