# Real RTL traces for TraceLens

A small Verilog design, a cocotb testbench and a Python reference model that together produce RTL/TLM trace pairs from a real simulation, with known bugs in the model.

| File | What it is |
|---|---|
| `pkt_filter.v` | Packet-filter peripheral: register bus (CTRL, FILTER_CFG, STATUS, IRQ_MASK, KEY0, KEY1) and an IDLE → FILTER_ACTIVE → FILTER_DONE FSM with an error response on bad CRC |
| `tb/stimulus.py` | Shared stimulus and transaction ids |
| `tb/test_pkt_filter.py` | cocotb test: drives the RTL and records the RTL log |
| `tb/ref_model.py` | Loosely timed reference model (the "TLM"), with switchable bugs |
| `run.py` | Builds once, runs every case, writes `traces/` and `traces/manifest.json` |

```bash
sudo apt-get install iverilog        # or Verilator >= 5.036 (cocotb 2.x requirement)
pip install -r requirements.txt
python run.py                        # 7 example cases
python run.py --regression 24        # plus a 24-test regression run
TL_BUGS=STATE_SKIP,BYTE_SWAP TL_SEED=5 ...   # env vars the cocotb test reads, see tb/test_pkt_filter.py
```

Model bugs: `BYTE_SWAP`, `STALE_REGISTER`, `STATE_SKIP`, `DROPPED_RESPONSE`, `CONSTANT_TIME_SHIFT`.

The runner picks Verilator when it is 5.036 or newer, otherwise Icarus. The committed traces were made with Icarus 12, and CI checks that they are reproduced exactly.
