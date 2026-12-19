"use client";

import { useState } from "react";
import { api, MECHANISMS, type RtlExample, type ScenarioInput as Input } from "../lib/api";

type Mode = "demo" | "rtl" | "upload" | "paste";

const label = (m: string) => m.toLowerCase().replace(/_/g, " ");

export default function ScenarioInput({
  busy,
  onSubmit,
}: {
  busy: boolean;
  onSubmit: (input: Input) => void;
}) {
  const [mode, setMode] = useState<Mode>("demo");
  const [mechs, setMechs] = useState<string[]>(["STATE_SKIP"]);
  const [seed, setSeed] = useState(3);
  const [threshold, setThreshold] = useState(100);
  const [rtl, setRtl] = useState("");
  const [tlm, setTlm] = useState("");
  const [rtlName, setRtlName] = useState<string | null>(null);
  const [tlmName, setTlmName] = useState<string | null>(null);
  const [examples, setExamples] = useState<RtlExample[] | null>(null);
  const [example, setExample] = useState("state_skip");
  const [exampleError, setExampleError] = useState<string | null>(null);

  async function openRtl() {
    setMode("rtl");
    if (examples) return;
    try {
      const r = await api.examples();
      setExamples(r.examples);
      if (r.examples.length && !r.examples.some((e) => e.name === example)) setExample(r.examples[0].name);
    } catch (e) {
      setExampleError(e instanceof Error ? e.message : "Could not load examples");
    }
  }

  function toggle(m: string) {
    setMechs((cur) => (cur.includes(m) ? cur.filter((x) => x !== m) : [...cur, m]));
  }

  async function readFile(file: File | undefined, side: "rtl" | "tlm") {
    if (!file) return;
    const text = await file.text();
    if (side === "rtl") {
      setRtl(text);
      setRtlName(file.name);
    } else {
      setTlm(text);
      setTlmName(file.name);
    }
  }

  function submit() {
    if (mode === "demo") {
      onSubmit({ demo: { mechanisms: mechs, seed }, timing_threshold_ns: threshold });
    } else if (mode === "rtl") {
      onSubmit({ example, timing_threshold_ns: threshold });
    } else {
      onSubmit({
        rtl_log: rtl,
        tlm_log: tlm,
        name: rtlName ?? undefined,
        timing_threshold_ns: threshold,
      });
    }
  }

  const ready = mode === "demo" || (mode === "rtl" ? !!examples?.length : rtl.trim() !== "" && tlm.trim() !== "");
  const tab = (m: Mode, text: string) => (
    <button
      key={m}
      onClick={() => (m === "rtl" ? openRtl() : setMode(m))}
      className={`px-3 py-1.5 text-sm rounded-md ${
        mode === m ? "bg-gray-800 text-white" : "text-gray-400 hover:text-gray-200"
      }`}
    >
      {text}
    </button>
  );

  return (
    <section className="bg-gray-900 border border-gray-800 rounded-lg p-4">
      <div className="flex items-center justify-between mb-4">
        <h2 className="font-semibold">1. Load a scenario</h2>
        <div className="flex gap-1 bg-gray-950 rounded-lg p-1">
          {tab("demo", "Demo bug")}
          {tab("rtl", "Real RTL example")}
          {tab("upload", "Upload logs")}
          {tab("paste", "Paste logs")}
        </div>
      </div>

      {mode === "demo" && (
        <div className="space-y-3">
          <p className="text-sm text-gray-400">
            Generate a synthetic RTL/TLM pair with one or more injected bug mechanisms. Pick none for a clean pair.
          </p>
          <div className="flex flex-wrap gap-2">
            {MECHANISMS.map((m) => (
              <button
                key={m}
                onClick={() => toggle(m)}
                className={`px-3 py-1 rounded-full text-sm border ${
                  mechs.includes(m)
                    ? "bg-blue-600/20 border-blue-500 text-blue-200"
                    : "border-gray-700 text-gray-400 hover:border-gray-500"
                }`}
              >
                {label(m)}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-2 text-sm text-gray-400">
            Seed
            <input
              type="number"
              value={seed}
              onChange={(e) => setSeed(Number(e.target.value) || 0)}
              className="w-20 bg-gray-950 border border-gray-700 rounded px-2 py-1 text-gray-100"
            />
          </label>
        </div>
      )}

      {mode === "rtl" && (
        <div className="space-y-3">
          <p className="text-sm text-gray-400">
            Traces from simulating the Verilog <code>pkt_filter</code> design with cocotb, compared against a Python
            reference model with a known bug switched on (see <code>rtl/</code>).
          </p>
          {exampleError && <p className="text-sm text-red-300">{exampleError}</p>}
          {examples && (
            <div className="flex flex-wrap gap-2">
              {examples.map((e) => (
                <button
                  key={e.name}
                  onClick={() => setExample(e.name)}
                  className={`px-3 py-1 rounded-full text-sm border ${
                    example === e.name
                      ? "bg-blue-600/20 border-blue-500 text-blue-200"
                      : "border-gray-700 text-gray-400 hover:border-gray-500"
                  }`}
                >
                  {label(e.name)}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {mode === "upload" && (
        <div className="grid sm:grid-cols-2 gap-4">
          {(["rtl", "tlm"] as const).map((side) => (
            <label
              key={side}
              className="flex flex-col items-center justify-center gap-1 border border-dashed border-gray-700 rounded-lg p-6 cursor-pointer hover:border-gray-500"
            >
              <span className="font-medium">{side.toUpperCase()} log</span>
              <span className="text-sm text-gray-400">
                {(side === "rtl" ? rtlName : tlmName) ?? "Choose a .log or .txt file"}
              </span>
              <input
                type="file"
                accept=".log,.txt,text/plain"
                className="sr-only"
                onChange={(e) => readFile(e.target.files?.[0], side)}
              />
            </label>
          ))}
          <p className="sm:col-span-2 text-xs text-gray-500">
            Format: <code>timestamp_ns | txn_id | EVENT_TYPE | key=value ...</code>, one event per line. See
            docs/log_format.md.
          </p>
        </div>
      )}

      {mode === "paste" && (
        <div className="grid sm:grid-cols-2 gap-4">
          {(["rtl", "tlm"] as const).map((side) => (
            <textarea
              key={side}
              value={side === "rtl" ? rtl : tlm}
              onChange={(e) => (side === "rtl" ? setRtl(e.target.value) : setTlm(e.target.value))}
              placeholder={`Paste the ${side.toUpperCase()} log here...`}
              className="h-40 bg-gray-950 border border-gray-700 rounded p-3 font-mono text-xs"
            />
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-4 mt-4">
        <button
          onClick={submit}
          disabled={busy || !ready}
          className="bg-blue-600 hover:bg-blue-500 disabled:bg-gray-700 disabled:text-gray-500 text-white font-medium px-5 py-2 rounded-md"
        >
          {busy ? "Analyzing..." : "Analyze"}
        </button>
        <label className="flex items-center gap-2 text-sm text-gray-400">
          Timing threshold (ns)
          <input
            type="number"
            value={threshold}
            onChange={(e) => setThreshold(Number(e.target.value) || 0)}
            className="w-20 bg-gray-950 border border-gray-700 rounded px-2 py-1 text-gray-100"
          />
        </label>
      </div>
    </section>
  );
}
