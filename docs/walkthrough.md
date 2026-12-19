# TraceLens walkthrough (5 minutes)

A demo script for showing TraceLens to someone, for example in an interview or a design review. Every step works without an API key.

## 0. Start it

```bash
docker compose up --build
# open http://localhost:3000
```

## 1. The problem (30 s)

> RTL and the TLM reference model run the same test and disagree. Someone has to scan thousands of log lines to find *where* they first diverged and *why*. A plain diff gives you hundreds of mismatches. Most of them are consequences, not causes.

## 2. One real failing test (2 min)

1. In **Single test**, open **Real RTL example** and pick **state skip and time shift**. These traces come from simulating the Verilog `pkt_filter` in `rtl/` with cocotb, against a Python reference model with two bugs switched on.
2. Click **Analyze**. The deterministic engine reports **67 findings**: 12 state mismatches and 55 timing mismatches. The first divergence is a state mismatch on TXN0004.
   > A diff would stop here and hand you 67 problems.
3. Click **Run triage agent**. The Investigator explores the traces through the same MCP tools Claude Desktop can use, and proposes ranked hypotheses with cited log lines.
4. Point at the **verified** badges. The Verifier re-ran a deterministic check for each hypothesis: *the TLM skips FILTER_ACTIVE* (12 findings) and *the TLM is consistently 300 ns late from TXN0028* (55 findings). Together they explain **67 of 67** findings.
   > The LLM proposes, the code decides. Without that, 86% of first-divergence guesses under timing noise were confidently wrong. With it, 0% were.
5. In the trace view on the right, click an evidence chip. Values that differ are in amber.
6. Click **Accept**. The verdict is saved as a label for growing the eval set (`/data/labels.jsonl` in the backend container).

## 3. A whole regression run (1.5 min)

1. Switch to **Regression run** and choose **Simulated RTL run**, which is 24 tests from the same RTL. Click **Run batch triage**.
2. The result is 6 root causes plus clean, from **6 agent runs for 24 tests**. The other tests were confirmed by re-running the verified checks in code.
   > The agent runs once per bug, not once per test. On a 60-test synthetic run that's 6 to 8 times fewer LLM calls, with the same accuracy as triaging every test.
3. Expand a cluster and click **Open** on any test to drop into its single-test view.

## 4. How it's built (1 min)

- **Deterministic core:** parse, align, detect (7 types), localize. FastAPI.
- **MCP server:** the engine, queries and checks as 13 tools (`python -m mcp_server`).
- **Agents:** an Investigator (OpenAI or Claude, switchable), a Verifier that is code, not an LLM, a report writer, a human checkpoint, and a batch Supervisor.
- **Evals:** five benchmarks in `backend/evals/` (synthetic symptoms, bug mechanisms, agent, batch, real RTL). CI runs them, re-simulates the RTL, and smoke-tests the Docker stack.

## Using a real LLM

Put a key in `.env` (see `.env.example`), restart, and pick **OpenAI** or **Claude** in the triage panel. To measure the agent itself:

```bash
cd backend
python -m evals.agent_eval --provider anthropic --out evals/results
python -m evals.rtl_eval --provider anthropic
```

## Hosting a demo

The stack is two containers with no database, so any Docker host works. Expose only port 3000: the dashboard proxies `/api/*` to the backend, using `BACKEND_URL`, read at runtime. If you add an API key on a public host, put the demo behind authentication first, because every triage run spends tokens.
