"use client";

import { useState } from "react";
import { api, type ScenarioInput as Input, type ScenarioSummary, type TraceRow, type TriageSession } from "./lib/api";
import ScenarioInput from "./ui/ScenarioInput";
import SummaryBar from "./ui/SummaryBar";
import TraceView from "./ui/TraceView";
import TriagePanel from "./ui/TriagePanel";

export default function Home() {
  const [summary, setSummary] = useState<ScenarioSummary | null>(null);
  const [rows, setRows] = useState<TraceRow[]>([]);
  const [session, setSession] = useState<TriageSession | null>(null);
  const [focusTxn, setFocusTxn] = useState<string | null>(null);
  const [busy, setBusy] = useState<"load" | "triage" | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run<T>(kind: "load" | "triage", fn: () => Promise<T>): Promise<T | undefined> {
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
        <header className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <h1 className="text-2xl font-bold">TraceLens</h1>
          <p className="text-gray-400 text-sm">
            RTL vs. TLM trace debugger: deterministic analysis, an investigating agent, a code verifier, and you.
          </p>
        </header>

        <ScenarioInput busy={busy === "load"} onSubmit={load} />

        {error && <div className="bg-red-950 border border-red-800 text-red-300 rounded-lg p-3 text-sm">{error}</div>}

        {summary && (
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
