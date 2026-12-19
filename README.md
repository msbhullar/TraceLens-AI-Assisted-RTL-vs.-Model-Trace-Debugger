# TraceLens

An AI-assisted simulation trace debugger. TraceLens compares an RTL simulation log against a SystemC/TLM functional-model log, detects every mismatch, pinpoints the first point of divergence, and can ask an LLM for a plain-English debug summary of the result.

> **Core design principle:** the deterministic engine does the debugging. The LLM explains it.

![TraceLens dashboard: verified triage report next to the side-by-side RTL/TLM trace](docs/images/dashboard.png)

## Quick start

```bash
docker compose up --build        # dashboard on http://localhost:3000, API on :8000
```

No API key needed. Pick **Real RTL example**, then **Analyze**, then **Run triage agent**. For a guided demo, see [docs/walkthrough.md](docs/walkthrough.md). To use OpenAI or Claude for the agent, copy `.env.example` to `.env` and add a key. Add the MCP server on :8001 with `docker compose --profile mcp up --build`.

---

## The problem

In hardware validation, engineers run the same test on the RTL and on a TLM reference model and compare the results. When they disagree, someone has to scan thousands of log lines to find where behavior first diverged. TraceLens automates that: **parse → align → detect → localize → explain**.

---

## Features

- **Log parsing:** turns RTL and TLM logs into typed `TraceEvent`s (Pydantic). Format spec: [docs/log_format.md](docs/log_format.md).
- **Trace alignment:** pairs RTL and TLM events by `txn_id`, falling back to `(event_type, addr)` when IDs drift.
- **Mismatch detection:** 7 categories: address, data, state, timing, missing transaction, extra transaction, ordering.
- **First-divergence localization:** orders findings by simulated time and reports the earliest one.
- **LLM explanation (optional):** sends only the structured findings, never raw logs, to OpenAI `gpt-4o-mini` for a short debug summary.
- **REST API:** FastAPI `POST /analyze` and `GET /health`.
- **Investigator agent:** an LLM agent (OpenAI or Claude) that investigates a divergence through the MCP tools, runs deterministic checks, and submits ranked root-cause hypotheses with cited log lines that are verified in code.
- **MCP server:** the engine, queries and checks as 13 MCP tools, so Claude Desktop, Claude Code or any MCP client can debug traces directly.
- **Dashboard:** load a scenario (upload log files, paste, or generate a demo bug), run the triage agent, see each hypothesis with its verifier result, accept/edit/reject it, download the Markdown report, and inspect RTL and TLM side by side with mismatches highlighted.
- **Synthetic generators + evaluation harness:** RTL/TLM pairs with labelled injected symptoms, and scenarios driven by real bug *mechanisms* (time shift, byte swap, stale register, state skip, dropped response), scored against ground truth.
- **Tool layer:** read-only queries and deterministic root-cause checks over an analyzed scenario, the building blocks for the MCP server and triage agents.

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend API | Python 3.11+, FastAPI, Uvicorn |
| Parsing, alignment, detection | Python, Pydantic |
| LLM explanation | OpenAI Python SDK (`gpt-4o-mini`) |
| Investigator agent | OpenAI or Anthropic Python SDK, switchable |
| Frontend | Next.js 16, React 19, Tailwind CSS 4 |
| MCP server | Official MCP Python SDK (`mcp` 2.x) |
| RTL simulation | Verilog, cocotb 2.x, Icarus Verilog (or Verilator 5.036+) |
| Packaging | Docker, Docker Compose |
| Tests and CI | pytest, GitHub Actions (backend, frontend, RTL re-simulation, Docker stack) |

---

## Project structure

```
backend/
  app/
    main.py                     FastAPI app, CORS, /health
    api/routes.py               POST /analyze: runs the whole pipeline
    api/triage_routes.py        /scenarios (+ /trace, /findings), /triage, /triage/{id}/verdict
    api/schemas.py              request/response models
    models/events.py            TraceEvent and enums
    parser/log_parser.py        log text -> TraceEvents
    parser/synthetic_generator.py  RTL/TLM pairs with one injected symptom
    parser/mechanism_generator.py  RTL/TLM pairs with root-cause bug mechanisms
    pipeline.py                 parse -> align -> detect -> localize in one call
    store/                      in-memory store of analyzed scenarios (scenario_id)
    tools/queries.py            summary, first divergence, windows, register history, ...
    tools/checks.py             deterministic root-cause checks
    alignment/aligner.py        RTL <-> TLM matching
    detection/detector.py       7 mismatch categories
    localization/localizer.py   first divergence + timeline
    llm/explainer.py            optional LLM summary
  mcp_server/                   MCP server (python -m mcp_server)
  agents/                       Investigator agent (python -m agents)
    investigator.py             tool-calling loop over the MCP tools
    verifier.py                 deterministic checks on every hypothesis
    report.py                   Markdown triage report
    triage.py                   investigate -> verify -> retry -> human review, verdict labels
    batch.py                    Supervisor: cluster a regression run (python -m agents.batch)
    llm.py                      OpenAI / Anthropic providers behind one interface
    schemas.py                  TriageReport / Hypothesis / Evidence
    policy.py                   rule-based stand-in used by CI (not an LLM)
  evals/                        benchmarks: run_eval, mechanism_eval, agent_eval, batch_eval, rtl_eval
    results/                    latest measured results
  tests/                        pytest suite (runs offline)
rtl/
  pkt_filter.v                  Verilog packet-filter peripheral
  tb/                           cocotb testbench, reference model, stimulus
  run.py                        simulate and write trace pairs + manifest
  traces/                       committed RTL/TLM trace pairs
docker-compose.yml              dashboard + API (+ MCP server with --profile mcp)
frontend/
  app/api/[...path]/route.ts    same-origin proxy to the backend (BACKEND_URL)
  app/page.tsx                  dashboard: load -> triage -> verdict, trace view
  app/ui/                       ScenarioInput, SummaryBar, TriagePanel, TraceView, BatchPanel
  app/lib/api.ts                typed client for the backend
docs/
  log_format.md                 log format and mismatch categories
```

---

## Architecture

```
RTL log + TLM log  (dashboard or POST /analyze)
        │
        ▼
Parser ──► typed TraceEvents (RTL, TLM)
        │
        ▼
Aligner ──► matched pairs + missing-in-TLM + extra-in-TLM
        │
        ▼
Detector ──► findings in 7 categories
        │
        ▼
Localizer ──► first divergence + time-ordered timeline
        │
        ▼ (optional, include_explanation=true)
LLM explainer ──► short debug summary built only from the findings
        │
        ▼
JSON response / dashboard
```

---

## Getting started

### Backend

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

The LLM summary is optional. To turn it on, set a key before starting the server:

```bash
export OPENAI_API_KEY=your_key_here
```

Without a key, `/analyze` still returns all findings and reports the explanation as unavailable.

### Frontend

```bash
cd frontend
npm install
npm run dev
# open http://localhost:3000. The page calls /api/*, which the Next.js server
# proxies to BACKEND_URL (default http://127.0.0.1:8000, read at runtime)
```

Start with **Demo bug**, pick one or two mechanisms, click **Analyze**, then **Run triage agent**. The rule policy needs no API key; OpenAI and Claude need the backend to have `OPENAI_API_KEY` or Anthropic credentials. Clicking any transaction, evidence chip or the root transaction scrolls the trace to it.

### API example

```bash
curl -s http://127.0.0.1:8000/analyze \
  -H 'Content-Type: application/json' \
  -d '{"rtl_log": "...", "tlm_log": "...", "timing_threshold_ns": 100, "include_explanation": false}'
```

The response holds `total_findings`, `first_divergence`, the time-ordered `timeline` and an optional `explanation`.

---

## Use TraceLens over MCP

`backend/mcp_server` exposes TraceLens as an [MCP](https://modelcontextprotocol.io) server. Every tool is read-only over the deterministic engine and returns small JSON results.

| Group | Tools |
|---|---|
| Load | `analyze_logs` (text), `analyze_log_files` (paths), `generate_demo_scenario` |
| Investigate | `list_scenarios`, `get_summary`, `get_first_divergence`, `list_findings`, `get_window`, `get_register_history`, `get_state_trace`, `compare_field` |
| Confirm | `list_checks`, `run_check` |

It also serves resources (`tracelens://scenarios/{id}/rtl`, `/tlm`, `/summary`) and a `triage_divergence` prompt.

```bash
cd backend
python -m mcp_server                              # stdio
python -m mcp_server --transport streamable-http  # http://127.0.0.1:8001/mcp
```

**Claude Desktop:** add this to `claude_desktop_config.json`, with your own paths:

```json
{
  "mcpServers": {
    "tracelens": {
      "command": "/absolute/path/to/backend/.venv/bin/python",
      "args": ["-m", "mcp_server"],
      "env": { "PYTHONPATH": "/absolute/path/to/backend" }
    }
  }
}
```

**Claude Code:**

```bash
claude mcp add tracelens -e PYTHONPATH=/absolute/path/to/backend -- /absolute/path/to/backend/.venv/bin/python -m mcp_server
```

Then try: *"Generate a TraceLens demo scenario with a STATE_SKIP bug and find the root cause."*

---

## Investigator agent

The Investigator is a tool-calling loop over the MCP server (through a real MCP client, in-process). It sees only the read-only investigation and check tools, has a budget of 8 tool calls, and must finish by calling `submit_report` with up to 3 ranked hypotheses. Each hypothesis names its mechanism, root transaction, the check that tests it, cited RTL/TLM log lines, a predicted observation and a confidence. Afterwards every cited `(log, line, txn_id)` is checked against the scenario, so invented evidence is flagged.

```bash
cd backend
export OPENAI_API_KEY=...            # for --provider openai
ant auth login                       # or export ANTHROPIC_API_KEY=..., for --provider anthropic

python -m agents --demo STATE_SKIP --provider openai
python -m agents --demo CONSTANT_TIME_SHIFT BYTE_SWAP --provider anthropic
python -m agents --rtl run.rtl.log --tlm run.tlm.log --provider openai
python -m agents --demo STATE_SKIP --provider rule-policy    # no key: scripted reference
```

| Setting | Default |
|---|---|
| `TRACELENS_PROVIDER` | `openai` (or `anthropic`) |
| `TRACELENS_MODEL` | `gpt-4o-mini` for OpenAI, `claude-opus-5-5` for Anthropic |
| `TRACELENS_EFFORT` | `medium` (Anthropic only) |

The Anthropic provider enables server-side refusal fallbacks, so a declined request is retried on a fallback model within the same call.

## Verified triage: Verifier, report and human review

The Investigator proposes; code decides. After the agent submits its report:

1. **Verifier** (`agents/verifier.py`, no LLM): runs the deterministic check that matches each hypothesis's mechanism, confirms the claimed root transaction is one the check explains (and corrects it if not), and moves verified hypotheses to the top. A hypothesis with no matching check is marked as needing a human.
2. **Retry**: if a check failed and none passed, the Investigator runs once more with the verifier's findings as feedback.
3. **Report writer** (`agents/report.py`): a deterministic Markdown report with the root cause, verification status, hypotheses table, cited raw log lines, what's still unexplained, and where to look in the RTL.
4. **Human checkpoint**: the session waits as `pending_review`. The engineer accepts, edits or rejects it, and each verdict is appended to `backend/data/labels.jsonl` (or `$TRACELENS_LABELS`) so real decisions can grow the eval set.

```bash
cd backend && uvicorn app.main:app --reload
curl -s localhost:8000/scenarios -H 'content-type: application/json' \
  -d '{"demo": {"mechanisms": ["STATE_SKIP"], "seed": 3}}'                 # -> scenario_id
curl -s localhost:8000/triage -H 'content-type: application/json' \
  -d '{"scenario_id": "s_...", "provider": "rule-policy"}'                  # or openai / anthropic
curl -s localhost:8000/triage/t_.../verdict -H 'content-type: application/json' \
  -d '{"verdict": "accept"}'
```

| Endpoint | Purpose |
|---|---|
| `POST /scenarios` | analyze `rtl_log` + `tlm_log`, or build a `demo`; returns the summary and `scenario_id` |
| `GET /scenarios/{id}` | summary of a stored scenario |
| `GET /scenarios/{id}/trace` | RTL and TLM events paired row by row, with mismatch types (for the side-by-side view) |
| `GET /scenarios/{id}/findings` | all findings in time order |
| `POST /triage` | Investigator, Verifier and retry; returns the session and its Markdown report |
| `GET /triage/{id}` | the session and report |
| `POST /triage/{id}/verdict` | `accept`, `edit` (with `mechanism` and/or `root_txn_id`) or `reject` |

### Agent benchmark

```bash
cd backend
python -m evals.agent_eval                                        # references only, no key
python -m evals.agent_eval --provider openai --out evals/results   # adds the agent, with and without the verifier (paid API calls)
```

Reference results without an LLM ([report](backend/evals/results/agent_references.md)), 33 scenarios per profile. With the verifier, "confidently wrong" means the top answer is wrong **and** passed a check; an unverified answer is shown as unconfirmed and sent to a human instead.

| Metric | First-divergence rule | + Verifier | Run every check |
|---|---|---|---|
| **Exact timestamps** | | | |
| Top-1 mechanism | 69.0% | 69.0% | 100.0% |
| Root transaction | 100.0% | 100.0% | 100.0% |
| Confidently wrong | 31.0% | 0.0% | 0.0% |
| Clean false alarm | 0.0% | 0.0% | 0.0% |
| Sent to human | | 12.1% | |
| **TLM jitter 0-150 ns** | | | |
| Top-1 mechanism | 13.8% | 13.8% | 100.0% |
| Root transaction | 0.0% | 13.8% | 100.0% |
| Confidently wrong | 86.2% | 0.0% | 0.0% |
| Clean false alarm | 100.0% | 0.0% | 0.0% |
| Sent to human | | 75.8% | |

The verifier can't make a weak guesser smarter, but it stops it from being confidently wrong: under timing noise, confident errors drop from 86% to 0% and the uncertain cases go to a human instead. Running every check is perfect here because the check library matches the synthetic bug set exactly; it is an upper reference, not something that carries over to unknown bugs. The LLM agent's numbers go in this table once it has been run with an API key.

## Batch mode: cluster a regression run

A nightly regression can fail hundreds of tests that share a few real bugs. The Supervisor (`agents/batch.py`) groups them by verified root cause without running the agent on every test:

1. Pre-group in code by fingerprint (the set of mismatch types). Tests with no findings go straight to CLEAN.
2. Triage one representative per group with the Investigator and Verifier.
3. Re-run the representative's verified checks on every other member, in code. A member joins the cluster only if those checks pass, explain about as much as on the representative, and exactly the same library checks pass on both, so a test with an extra bug isn't folded in.
4. Members that don't confirm get their own agent run, up to `max_agent_runs`; the rest are marked unconfirmed for a human.

Inside a cluster the check details (register, skipped state, delay, annotation) are listed as variants.

```bash
cd backend
python -m agents.batch --dir path/to/regress/            # <test>.rtl.log + <test>.tlm.log pairs
python -m agents.batch --demo 40 --jitter 150            # synthetic run, rule policy, no key
python -m agents.batch --dir regress/ --provider anthropic --max-agent-runs 10
```

API: `POST /batches` takes any mix of `scenario_ids`, uploaded `pairs` and a `demo` spec and returns the clusters plus a Markdown summary. `GET /batches/{id}` returns a stored batch. In the dashboard, open **Regression run**, upload all the log files at once, and click **Open** on any test to see its trace and triage.

![Regression run view](docs/images/batch.png)

### Batch benchmark

```bash
python -m evals.batch_eval                    # rule policy, no key
python -m evals.batch_eval --provider openai  # LLM agent (paid API calls)
```

60-test synthetic regression with a skewed bug mix (a few bugs hit many tests, 10% clean). Full report: [batch_references.md](backend/evals/results/batch_references.md).

| Metric | Group by first divergence | Triage every test | Supervisor |
|---|---|---|---|
| **Exact timestamps** | | | |
| Label accuracy | 88.3% | 100.0% | 100.0% |
| Wrong confirmed | 11.7% | 0.0% | 0.0% |
| ARI vs ground truth | 0.81 | 1.00 | 1.00 |
| Agent runs per test | 0 | 0.95 | **0.12** |
| **TLM jitter 0-150 ns** | | | |
| Label accuracy | 18.3% | 95.0% | 95.0% |
| Wrong confirmed | 81.7% | 0.0% | 0.0% |
| Unconfirmed (to a human) | 0.0% | 5.0% | 5.0% |
| ARI vs ground truth | 0.00 | 0.99 | 0.99 |
| Agent runs per test | 0 | 1.00 | **0.17** |

The Supervisor groups exactly as well as triaging every test, with 6-8x fewer agent runs, which is what keeps an LLM-backed batch affordable. Under jitter, the unconfirmed 5% are the clean tests: timing noise alone matches no check, so they go to a human instead of being labelled.

## Real RTL traces (Verilog + cocotb)

Everything above runs on synthetic logs. `rtl/` closes that gap with a real design and a real simulator:

- `rtl/pkt_filter.v` is a small packet-filter peripheral in Verilog: a register file on a simple bus, and an FSM that goes IDLE → FILTER_ACTIVE → FILTER_DONE with a config-dependent latency and an error response on bad CRC.
- `rtl/tb/test_pkt_filter.py` is a cocotb testbench. It drives the stimulus and records what the RTL actually did as the **RTL log**.
- `rtl/tb/ref_model.py` is a loosely timed Python reference model fed the same stimulus, which writes the **TLM log**. Its latency estimate differs from the RTL by a few tens of nanoseconds, as real TLM models do. Five realistic model bugs can be switched on: an endianness bug on a register read, a one-deep write buffer (stale read), a skipped FSM state, a dropped error response, and an extra fixed delay.

```bash
sudo apt-get install iverilog          # or Verilator >= 5.036
pip install -r rtl/requirements.txt    # cocotb 2.x
cd rtl && python run.py --regression 24    # writes traces/ and traces/manifest.json (ground truth)
cd ../backend && python -m evals.rtl_eval   # TraceLens on those traces
```

The traces are committed in [`rtl/traces/`](rtl/traces), so you can upload them in the dashboard or run `rtl_eval` without a simulator. CI re-simulates the design, checks that the committed traces are reproduced byte for byte, and checks the results ([report](backend/evals/results/rtl_references.md)):

| Case | Model bug | Findings | Verified conclusion |
|---|---|---|---|
| clean | none | none | CLEAN |
| byte_swap | BYTE_SWAP | DATA_MISMATCH x12 | BYTE_SWAP (12/12 explained) |
| stale_register | STALE_REGISTER | DATA_MISMATCH x6 | STALE_REGISTER (6/6) |
| state_skip | STATE_SKIP | STATE_MISMATCH x12 | STATE_SKIP (12/12) |
| dropped_response | DROPPED_RESPONSE | MISSING_TRANSACTION x4 | DROPPED_RESPONSE (4/4) |
| time_shift | CONSTANT_TIME_SHIFT | TIMING_MISMATCH x55 | CONSTANT_TIME_SHIFT (55/55) |
| state_skip_and_time_shift | both | STATE x12, TIMING x55 | CONSTANT_TIME_SHIFT+STATE_SKIP (67/67) |

On a 24-test regression run, batch mode found all 7 groups (6 bugs plus clean) with 100% label accuracy and 0 wrong confirmations, using 6 agent runs.

**What the real traces taught us:** the first run flagged ORDERING_MISMATCH on the *clean* pair. The model's fixed latency estimate put some result frames a few nanoseconds after the next status poll. The synthetic data never showed this. The detector now tolerates reorders within the timing threshold, and the clean pair reports no findings.

---

## Synthetic logs

Real simulation logs are usually proprietary, so TraceLens ships a generator for a CAN XL / MACsec-style scenario: register reads and writes, bus accesses, packet TX/RX with protocol state, and testbench annotations such as `CRC_ERROR`.

```python
from app.parser.synthetic_generator import MismatchType, generate_pair

rtl_log, tlm_log, injected = generate_pair(
    n_transactions=40, seed=1, inject=MismatchType.STATE_MISMATCH
)
print(injected)  # ground truth: type, txn_id, description
```

Any of the 7 mismatch types can be injected, or `inject=None` for a clean pair.

---

## Evaluation

```bash
cd backend
python -m evals.run_eval --out evals/results
```

This builds 400 labelled scenarios per profile (50 seeds × 7 mismatch types + 50 clean pairs, one injected bug each) and scores the deterministic engine. Latest results ([full report](backend/evals/results/baseline.md)):

| Metric | Exact TLM timestamps | TLM jitter 0–50 ns | TLM jitter 0–150 ns |
|---|---|---|---|
| Detection rate | 100.0% | 93.4% | 100.0% |
| First-divergence type accuracy | 100.0% | 93.4% | 14.3% |
| First-divergence localization accuracy | 100.0% | 93.4% | 0.0% |
| False-positive rate on clean runs | 0.0% | 0.0% | 100.0% |

**How to read this:** on clean synthetic data, where the TLM log is an exact copy of RTL plus one bug, the engine is perfect. Real TLM models are only loosely timed, so the jitter profiles add random delay to every TLM timestamp. Once that delay can exceed the fixed 100 ns timing threshold, timing noise floods the report and buries the real bug. That's the main weakness the roadmap below targets.

The 93.4% in the 0–50 ns column comes from one deliberate trade-off. Swaps between TLM events whose timestamps are reversed by less than the timing threshold aren't reported as ordering mismatches, because real traces showed that a loosely timed model reorders close events all the time (see [Real RTL traces](#real-rtl-traces-verilog--cocotb)). Jitter makes about half of the synthetic one-step swaps look exactly like that. A swap where the log order disagrees with the timestamps is always reported.

### Root-cause mechanism benchmark

```bash
cd backend
python -m evals.mechanism_eval --out evals/results
```

Real model bugs are causes that produce many symptoms. This benchmark injects 5 bug mechanisms, alone and in pairs (300 scenarios per profile), and asks two questions: does the earliest finding point at the root cause, and does the matching deterministic check confirm the mechanism? ([full report](backend/evals/results/mechanisms.md))

| Metric | Exact TLM timestamps | TLM jitter 0–50 ns | TLM jitter 0–150 ns |
|---|---|---|---|
| Mean findings per buggy scenario | 25.7 | 25.7 | 46.6 |
| First divergence on root transaction | 100.0% | 100.0% | 0.0% |
| Mechanism confirmed by its check | 100.0% | 100.0% | 99.7% |
| False confirmations per scenario | 0.00 | 0.00 | 0.00 |
| Findings explained by passing checks | 100.0% | 100.0% | 51.9% |

One bug produces about 26 findings on average, and under timing noise the first divergence no longer points at the cause. The checks still confirm the right mechanism almost every time, once you know which one to run. Choosing the right check and its arguments, and explaining the result, is the job of the triage agents in the next milestones.

---

## Tool layer

`backend/app/tools` works on a scenario held in the scenario store and returns small JSON results.

| Query | Returns |
|---|---|
| `get_summary` | Counts per mismatch type, first divergence, time range |
| `get_first_divergence` | Earliest finding with its RTL and TLM events |
| `list_findings` | Findings filtered by type and time window |
| `get_window` | RTL and TLM events around one transaction, annotations included |
| `get_register_history` | Every access to one address in both traces |
| `get_state_trace` | Protocol state over time in both traces |
| `compare_field` | One field of one transaction, RTL vs TLM |

| Check | Confirms |
|---|---|
| `constant_time_shift` | TLM is late by one constant delta from some point on (finds the start and the delta) |
| `byte_swap` | Data mismatches are byte-reversed RTL values |
| `stale_register` | Register reads return an older write instead of the latest |
| `state_skip` | TLM reports the next protocol state too early |
| `missing_after_annotation` | Every missing TLM transaction follows the same annotation (e.g. `CRC_ERROR`) |

Each check returns `passed`, a one-line summary, the findings it explains, cited evidence with line numbers, and the parameters it inferred.

---

## Tests

```bash
cd backend
pytest
```

The suite runs fully offline; the LLM call is mocked.

---

## Roadmap

1. **Foundation** (done): offline tests, format spec, evaluation harness, CI.
2. **Bug mechanisms and tool layer** (done): mechanism generator and benchmark, scenario store, queries, deterministic checks.
3. **MCP server** (done): the engine, queries and checks as MCP tools for Claude Desktop/Code and other MCP clients.
4. **Investigator agent** (done): OpenAI/Claude agent over the MCP tools with structured, citation-checked hypotheses and a benchmark.
5. **Verifier, report and human review** (done): every hypothesis checked in code, retry with feedback, Markdown report, accept/edit/reject saved as labels.
6. **Dashboard upgrade** (done): upload/paste/demo input, triage panel with verifier badges and verdicts, side-by-side trace view.
7. **Batch mode** (done): Supervisor clusters a regression run by verified root cause with one agent run per bug, plus a benchmark and dashboard view.
8. **Real RTL traces** (done): Verilog design simulated with cocotb against a Python reference model with switchable bugs; committed, reproducible traces; CI re-simulates and checks TraceLens's answers.
9. **Docker Compose and walkthrough** (done): two-container stack with healthchecks, a same-origin API proxy, real-RTL examples in the UI, a CI smoke test of the stack, and a 5-minute demo script.

---

## Author

Maninderjit Bhullar
Master of Computer Science, Arizona State University
