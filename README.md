# TraceLens

An AI-assisted simulation trace debugger. TraceLens compares an RTL simulation log against a SystemC/TLM functional-model log, detects every mismatch, pinpoints the first point of divergence, and can ask an LLM for a plain-English debug summary of the result.

> **Core design principle:** the deterministic engine does the debugging. The LLM explains it.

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
- **Dashboard:** Next.js page to paste two logs and view the findings, first divergence and summary.
- **Synthetic generator + evaluation harness:** generates RTL/TLM pairs with labelled injected bugs and scores the engine against them.

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend API | Python 3.11+, FastAPI, Uvicorn |
| Parsing, alignment, detection | Python, Pydantic |
| LLM explanation | OpenAI Python SDK (`gpt-4o-mini`) |
| Frontend | Next.js 16, React 19, Tailwind CSS 4 |
| Tests and CI | pytest, GitHub Actions |

---

## Project structure

```
backend/
  app/
    main.py                     FastAPI app, CORS, /health
    api/routes.py               POST /analyze: runs the whole pipeline
    api/schemas.py              request/response models
    models/events.py            TraceEvent and enums
    parser/log_parser.py        log text -> TraceEvents
    parser/synthetic_generator.py  RTL/TLM pairs with injected bugs
    alignment/aligner.py        RTL <-> TLM matching
    detection/detector.py       7 mismatch categories
    localization/localizer.py   first divergence + timeline
    llm/explainer.py            optional LLM summary
  evals/                        labelled dataset, metrics, run_eval.py
    results/baseline.md         latest measured results
  tests/                        pytest suite (runs offline)
frontend/
  app/page.tsx                  dashboard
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
# open http://localhost:3000 (expects the backend on http://127.0.0.1:8000)
```

### API example

```bash
curl -s http://127.0.0.1:8000/analyze \
  -H 'Content-Type: application/json' \
  -d '{"rtl_log": "...", "tlm_log": "...", "timing_threshold_ns": 100, "include_explanation": false}'
```

The response holds `total_findings`, `first_divergence`, the time-ordered `timeline` and an optional `explanation`.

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
| Detection rate | 100.0% | 100.0% | 100.0% |
| First-divergence type accuracy | 100.0% | 100.0% | 14.3% |
| First-divergence localization accuracy | 100.0% | 100.0% | 0.0% |
| False-positive rate on clean runs | 0.0% | 0.0% | 100.0% |

**How to read this:** on clean synthetic data, where the TLM log is an exact copy of RTL plus one bug, the engine is perfect. Real TLM models are only loosely timed, so the jitter profiles add random delay to every TLM timestamp. Once that delay can exceed the fixed 100 ns timing threshold, timing noise floods the report and buries the real bug. That's the main weakness the roadmap below targets.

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
2. Realistic bug mechanisms (constant time shift, byte swap, stale register, state skip, multi-bug) and a tool layer over the engine.
3. MCP server exposing the engine as tools for Claude Desktop/Code and other MCP clients.
4. Investigator agent that proposes root-cause hypotheses with cited evidence.
5. Verifier with deterministic checks, human accept/reject and report writer.
6. Dashboard upgrade: side-by-side trace view and triage panel.
7. Batch mode: cluster failures across a regression run by root cause.
8. Trace from real open-source RTL (Verilator + cocotb) against a Python reference model.
9. Docker Compose, hosted demo and walkthrough.

---

## Author

Maninderjit Bhullar
Master of Computer Science, Arizona State University
