"use client";

import { useState } from "react";
import type { BatchInput, BatchMember, BatchResult } from "../lib/api";

const PROVIDERS = [
  { value: "rule-policy", label: "Rule policy (no API key)" },
  { value: "openai", label: "OpenAI" },
  { value: "anthropic", label: "Claude (Anthropic)" },
];

type Pair = { name: string; rtl_log: string; tlm_log: string };

async function pairFiles(files: FileList): Promise<{ pairs: Pair[]; unmatched: string[] }> {
  const byStem = new Map<string, { rtl?: string; tlm?: string }>();
  const unmatched: string[] = [];
  for (const f of Array.from(files)) {
    const m = f.name.match(/^(.*)\.(rtl|tlm)\.(log|txt)$/i);
    if (!m) {
      unmatched.push(f.name);
      continue;
    }
    const entry = byStem.get(m[1]) ?? {};
    entry[m[2].toLowerCase() as "rtl" | "tlm"] = await f.text();
    byStem.set(m[1], entry);
  }
  const pairs: Pair[] = [];
  for (const [name, e] of byStem) {
    if (e.rtl !== undefined && e.tlm !== undefined) pairs.push({ name, rtl_log: e.rtl, tlm_log: e.tlm });
    else unmatched.push(`${name} (no ${e.rtl === undefined ? "RTL" : "TLM"} log)`);
  }
  return { pairs: pairs.sort((a, b) => a.name.localeCompare(b.name)), unmatched };
}

const CLUSTER_STYLE = (label: string) =>
  label === "CLEAN"
    ? "border-green-800 bg-green-950/30"
    : label === "UNCONFIRMED"
      ? "border-amber-800 bg-amber-950/30"
      : "border-gray-700 bg-gray-950/40";

export default function BatchPanel({
  busy,
  result,
  onRun,
  onOpen,
}: {
  busy: boolean;
  result: BatchResult | null;
  onRun: (input: BatchInput) => void;
  onOpen: (member: BatchMember) => void;
}) {
  const [mode, setMode] = useState<"demo" | "rtl" | "upload">("demo");
  const [tests, setTests] = useState(40);
  const [jitter, setJitter] = useState(0);
  const [seed, setSeed] = useState(7);
  const [provider, setProvider] = useState("rule-policy");
  const [maxRuns, setMaxRuns] = useState(20);
  const [pairs, setPairs] = useState<Pair[]>([]);
  const [unmatched, setUnmatched] = useState<string[]>([]);
  const [open, setOpen] = useState<string | null>(null);

  async function onFiles(files: FileList | null) {
    if (!files) return;
    const r = await pairFiles(files);
    setPairs(r.pairs);
    setUnmatched(r.unmatched);
  }

  function run() {
    const base = { provider, max_agent_runs: maxRuns };
    onRun(
      mode === "demo"
        ? { ...base, demo: { tests, seed, jitter_ns: jitter } }
        : mode === "rtl"
          ? { ...base, rtl_regression: true }
          : { ...base, pairs },
    );
  }

  function download() {
    if (!result) return;
    const url = URL.createObjectURL(new Blob([result.markdown], { type: "text/markdown" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `tracelens-${result.batch_id}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }

  const num = (v: number, set: (n: number) => void, w = "w-20") => (
    <input
      type="number"
      value={v}
      onChange={(e) => set(Number(e.target.value) || 0)}
      className={`${w} bg-gray-950 border border-gray-700 rounded px-2 py-1 text-gray-100`}
    />
  );

  return (
    <div className="space-y-5">
      <section className="bg-gray-900 border border-gray-800 rounded-lg p-4 space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="font-semibold">Cluster a regression run by root cause</h2>
          <div className="flex gap-1 bg-gray-950 rounded-lg p-1">
            {(["demo", "rtl", "upload"] as const).map((m) => (
              <button
                key={m}
                onClick={() => setMode(m)}
                className={`px-3 py-1.5 text-sm rounded-md ${mode === m ? "bg-gray-800 text-white" : "text-gray-400 hover:text-gray-200"}`}
              >
                {m === "demo" ? "Synthetic run" : m === "rtl" ? "Simulated RTL run" : "Upload log pairs"}
              </button>
            ))}
          </div>
        </div>
        <p className="text-sm text-gray-400">
          The supervisor groups tests by the mismatch types they show, runs the triage agent on one representative per
          group, then confirms every other test by re-running the representative&apos;s verified checks in code. Only
          tests that don&apos;t confirm get their own agent run.
        </p>

        {mode === "rtl" ? (
          <p className="text-sm text-gray-300">
            24 tests from simulating the Verilog <code>pkt_filter</code> design with cocotb, each compared against the
            reference model with one or two known bugs (or none).
          </p>
        ) : mode === "demo" ? (
          <div className="flex flex-wrap gap-4 text-sm text-gray-400">
            <label className="flex items-center gap-2">Tests {num(tests, setTests)}</label>
            <label className="flex items-center gap-2">TLM jitter (ns) {num(jitter, setJitter)}</label>
            <label className="flex items-center gap-2">Seed {num(seed, setSeed)}</label>
          </div>
        ) : (
          <div className="space-y-2">
            <label className="flex flex-col items-center gap-1 border border-dashed border-gray-700 rounded-lg p-6 cursor-pointer hover:border-gray-500">
              <span className="font-medium">Choose log files</span>
              <span className="text-sm text-gray-400">
                Name them <code>&lt;test&gt;.rtl.log</code> and <code>&lt;test&gt;.tlm.log</code>; select them all at once.
              </span>
              <input type="file" multiple accept=".log,.txt" className="sr-only" onChange={(e) => onFiles(e.target.files)} />
            </label>
            {pairs.length > 0 && <p className="text-sm text-gray-300">{pairs.length} test pairs ready.</p>}
            {unmatched.length > 0 && <p className="text-xs text-amber-300">Skipped: {unmatched.join(", ")}</p>}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-4 text-sm text-gray-400">
          <select
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            className="bg-gray-950 border border-gray-700 rounded px-2 py-1.5 text-gray-100"
          >
            {PROVIDERS.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
          <label className="flex items-center gap-2">Max agent runs {num(maxRuns, setMaxRuns)}</label>
          <button
            onClick={run}
            disabled={busy || (mode === "upload" && pairs.length === 0)}
            className="bg-violet-600 hover:bg-violet-500 disabled:bg-gray-700 disabled:text-gray-500 text-white font-medium px-5 py-2 rounded-md"
          >
            {busy ? "Clustering..." : "Run batch triage"}
          </button>
        </div>
      </section>

      {result && (
        <section className="bg-gray-900 border border-gray-800 rounded-lg p-4 space-y-4">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <div>
              <div className="text-xs text-gray-400">Tests</div>
              <div className="text-2xl font-bold">{result.scenarios}</div>
            </div>
            <div>
              <div className="text-xs text-gray-400">Root causes</div>
              <div className="text-2xl font-bold">
                {result.clusters.filter((c) => c.label !== "CLEAN" && c.label !== "UNCONFIRMED").length}
              </div>
            </div>
            <div>
              <div className="text-xs text-gray-400">Agent runs</div>
              <div className="text-2xl font-bold">{result.agent_runs}</div>
            </div>
            <div>
              <div className="text-xs text-gray-400">Confirmed in code</div>
              <div className="text-2xl font-bold">{result.confirmed_in_code}</div>
            </div>
            <div className="text-xs text-gray-500">
              {result.provider || "no agent"} / {result.model || "-"} · {result.seconds}s
            </div>
            <button
              onClick={download}
              className="ml-auto text-sm text-gray-300 border border-gray-700 hover:border-gray-500 px-3 py-1.5 rounded-md"
            >
              Download summary (.md)
            </button>
          </div>

          <div className="space-y-2">
            {result.clusters.map((c) => (
              <div key={c.cluster_id} className={`border rounded-lg ${CLUSTER_STYLE(c.label)}`}>
                <button
                  onClick={() => {
                    const key = `${result.batch_id}:${c.cluster_id}`;
                    setOpen(open === key ? null : key);
                  }}
                  className="w-full flex flex-wrap items-center gap-3 px-4 py-3 text-left"
                >
                  <span className="text-gray-500 text-sm w-8">{c.cluster_id}</span>
                  <span className="font-mono font-semibold">{c.label}</span>
                  <span className="text-sm text-gray-300">
                    {c.size} test{c.size === 1 ? "" : "s"}
                  </span>
                  <span className="flex flex-wrap gap-1">
                    {Object.entries(c.variants)
                      .slice(0, 4)
                      .map(([v, n]) => (
                        <span key={v} className="text-xs font-mono bg-gray-900 rounded px-2 py-0.5 text-gray-400">
                          {v} x{n}
                        </span>
                      ))}
                  </span>
                  <span className="ml-auto text-gray-500 text-sm">{open === `${result.batch_id}:${c.cluster_id}` ? "Hide" : "Show tests"}</span>
                </button>
                {open === `${result.batch_id}:${c.cluster_id}` && (
                  <table className="w-full text-sm border-t border-gray-800">
                    <tbody>
                      {c.members.map((m) => (
                        <tr key={m.scenario_id} className="border-t border-gray-800/60">
                          <td className="px-4 py-1.5 font-mono text-xs">{m.name ?? m.scenario_id}</td>
                          <td className="px-2 text-xs text-gray-400">
                            {m.how === "triaged" ? "agent run" : m.how === "confirmed" ? "confirmed in code" : m.how}
                          </td>
                          <td className="px-2 font-mono text-xs text-gray-400">{m.root_txn_ids.join(", ")}</td>
                          <td className="px-2 text-xs text-gray-500">{m.variants.join(" ")}</td>
                          <td className="px-4 text-right">
                            <button onClick={() => onOpen(m)} className="text-xs text-blue-300 hover:underline">
                              Open
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
