"use client";

import { useState } from "react";
import {
  api,
  type BatchInput,
  type BatchMember,
  type BatchResult,
  type ScenarioInput as Input,
  type ScenarioSummary,
  type TraceRow,
  type TriageSession,
} from "./lib/api";
import BatchPanel from "./ui/BatchPanel";
import ScenarioInput from "./ui/ScenarioInput";
import SummaryBar from "./ui/SummaryBar";
import TraceView from "./ui/TraceView";
import TriagePanel from "./ui/TriagePanel";

export default function Home() {
  const [summary, setSummary] = useState<ScenarioSummary | null>(null);
  const [rows, setRows] = useState<TraceRow[]>([]);
  const [session, setSession] = useState<TriageSession | null>(null);
  const [focusTxn, setFocusTxn] = useState<string | null>(null);
  const [busy, setBusy] = useState<"load" | "triage" | "batch" | null>(null);
  const [view, setView] = useState<"single" | "batch">("single");
  const [batch, setBatch] = useState<BatchResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run<T>(kind: "load" | "triage" | "batch", fn: () => Promise<T>): Promise<T | undefined> {
    setBusy(kind);
    setError(null);
    try {
      return await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(null);
    }
  }

  async function load(input: Input) {
    await run("load", async () => {
      const s = await api.createScenario(input);
      const t = await api.trace(s.scenario_id);
      setSummary(s);
      setRows(t.rows);
      setSession(null);
      setFocusTxn(s.first_divergence?.txn_ids[0] ?? null);
    });
  }

  async function runBatch(input: BatchInput) {
    const b = await run("batch", () => api.batch(input));
    if (b) setBatch(b);
  }

  async function openMember(m: BatchMember) {
    await run("load", async () => {
      const [s, t, sess] = await Promise.all([
        api.scenario(m.scenario_id),
        api.trace(m.scenario_id),
        m.triage_id ? api.getTriage(m.triage_id) : Promise.resolve(null),
      ]);
      setSummary(s);
      setRows(t.rows);
      setSession(sess);
      setFocusTxn(m.root_txn_ids[0] ?? s.first_divergence?.txn_ids[0] ?? null);
      setView("single");
    });
  }

  function jump(txnId: string) {
    setFocusTxn(txnId);
    requestAnimationFrame(() =>
      document.getElementById(`txn-${txnId}`)?.scrollIntoView({ behavior: "smooth", block: "center" }),
    );
  }

  async function triage(provider: string, model: string) {
    if (!summary) return;
    const s = await run("triage", () =>
      api.triage({ scenario_id: summary.scenario_id, provider, model: model || undefined }),
    );
    if (s) {
      setSession(s);
      const root = s.report?.hypotheses[0]?.root_txn_id;
      if (root) jump(root);
    }
  }

  async function verdict(v: Parameters<typeof api.verdict>[1]) {
    if (!session) return;
    const s = await run("triage", () => api.verdict(session.triage_id, v));
    if (s) setSession(s);
  }

  return (
    <main className="min-h-screen bg-gray-950 text-gray-100 px-4 py-6 sm:px-8">
      <div className="max-w-[1500px] mx-auto space-y-5">
        <header className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <h1 className="text-2xl font-bold">TraceLens</h1>
          <p className="text-gray-400 text-sm">
            RTL vs. TLM trace debugger: deterministic analysis, an investigating agent, a code verifier, and you.
          </p>
          <nav className="ml-auto flex gap-1 bg-gray-900 border border-gray-800 rounded-lg p-1">
            {(["single", "batch"] as const).map((v) => (
              <button
                key={v}
                onClick={() => setView(v)}
                className={`px-3 py-1.5 text-sm rounded-md ${view === v ? "bg-gray-800 text-white" : "text-gray-400 hover:text-gray-200"}`}
              >
                {v === "single" ? "Single test" : "Regression run"}
              </button>
            ))}
          </nav>
        </header>

        {error && <div className="bg-red-950 border border-red-800 text-red-300 rounded-lg p-3 text-sm">{error}</div>}

        {view === "batch" && (
          <BatchPanel busy={busy === "batch"} result={batch} onRun={runBatch} onOpen={openMember} />
        )}

        {view === "single" && <ScenarioInput busy={busy === "load"} onSubmit={load} />}

        {view === "single" && summary && (
          <>
            <SummaryBar summary={summary} onJump={jump} />
            <div className="grid gap-5 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] items-start">
              <TriagePanel
                key={summary.scenario_id}
                session={session}
                busy={busy === "triage"}
                onRun={triage}
                onVerdict={verdict}
                onJump={jump}
              />
              <TraceView rows={rows} focusTxn={focusTxn} onFocus={jump} />
            </div>
          </>
        )}
      </div>
    </main>
  );
}
