"use client";

import { useState } from "react";
import { MECHANISMS, type Hypothesis, type TriageSession } from "../lib/api";

const PROVIDERS = [
  { value: "rule-policy", label: "Rule policy (no API key)" },
  { value: "openai", label: "OpenAI" },
  { value: "anthropic", label: "Claude (Anthropic)" },
];

function Badge({ h }: { h: Hypothesis }) {
  const v = h.verification?.verified;
  if (v === true) return <span className="text-xs rounded px-2 py-0.5 bg-green-900 text-green-300">verified</span>;
  if (v === false) return <span className="text-xs rounded px-2 py-0.5 bg-red-900 text-red-300">check failed</span>;
  return <span className="text-xs rounded px-2 py-0.5 bg-gray-800 text-gray-300">needs a human</span>;
}

const STATUS_STYLE: Record<string, string> = {
  pending_review: "bg-amber-900 text-amber-200",
  accepted: "bg-green-900 text-green-200",
  edited: "bg-blue-900 text-blue-200",
  rejected: "bg-red-900 text-red-200",
  no_report: "bg-gray-800 text-gray-300",
};

export default function TriagePanel({
  session,
  busy,
  onRun,
  onVerdict,
  onJump,
}: {
  session: TriageSession | null;
  busy: boolean;
  onRun: (provider: string, model: string) => void;
  onVerdict: (v: { verdict: "accept" | "edit" | "reject"; mechanism?: string; root_txn_id?: string; note?: string }) => void;
  onJump: (txnId: string) => void;
}) {
  const [provider, setProvider] = useState("rule-policy");
  const [model, setModel] = useState("");
  const [editing, setEditing] = useState(false);
  const [mech, setMech] = useState<string>(MECHANISMS[0]);
  const [root, setRoot] = useState("");
  const [note, setNote] = useState("");

  const report = session?.report;
  const top = report?.hypotheses[0];

  function download() {
    if (!session) return;
    const blob = new Blob([session.markdown], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `tracelens-${session.triage_id}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <section className="bg-gray-900 border border-gray-800 rounded-lg p-4 space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="font-semibold mr-auto">2. Triage</h2>
        <select
          value={provider}
          onChange={(e) => setProvider(e.target.value)}
          className="bg-gray-950 border border-gray-700 rounded px-2 py-1.5 text-sm"
        >
          {PROVIDERS.map((p) => (
            <option key={p.value} value={p.value}>
              {p.label}
            </option>
          ))}
        </select>
        {provider !== "rule-policy" && (
          <input
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder={provider === "openai" ? "gpt-4o-mini" : "claude-opus-5-5"}
            className="w-40 bg-gray-950 border border-gray-700 rounded px-2 py-1.5 text-sm"
          />
        )}
        <button
          onClick={() => onRun(provider, model)}
          disabled={busy}
          className="bg-violet-600 hover:bg-violet-500 disabled:bg-gray-700 disabled:text-gray-500 text-white font-medium px-4 py-1.5 rounded-md"
        >
          {busy ? "Investigating..." : session ? "Run again" : "Run triage agent"}
        </button>
      </div>

      {!session && (
        <p className="text-sm text-gray-400">
          The Investigator agent explores the traces through the MCP tools and proposes ranked hypotheses. The
          Verifier then tests each one with a deterministic check before you see it.
        </p>
      )}

      {session && !report && (
        <div className="text-sm text-red-300">The agent ended without a report ({session.stopped_reason}).</div>
      )}

      {session && report && top && (
        <>
          <div className="flex flex-wrap items-center gap-2 text-xs text-gray-400">
            <span className={`rounded px-2 py-0.5 ${STATUS_STYLE[session.status] ?? ""}`}>
              {session.status.replace("_", " ")}
            </span>
            <span>
              {session.provider} / {session.model}
            </span>
            <span>
              {session.rounds} round(s), {session.tool_calls} tool calls, {session.seconds}s
            </span>
            {session.citations?.total ? (
              <span>
                citations {session.citations.valid}/{session.citations.total} valid
              </span>
            ) : null}
          </div>

          <div
            className={`rounded-lg border p-4 ${
              session.top_verified ? "border-green-800 bg-green-950/40" : "border-amber-800 bg-amber-950/40"
            }`}
          >
            <div className="flex items-center gap-2 mb-1">
              <span className="text-xs text-gray-400">Root cause</span>
              <Badge h={top} />
            </div>
            <div className="text-lg font-semibold font-mono">{top.mechanism}</div>
            <p className="text-sm text-gray-200 mt-1">{top.cause}</p>
            <div className="text-sm text-gray-400 mt-2">
              Root transaction{" "}
              {top.root_txn_id ? (
                <button onClick={() => onJump(top.root_txn_id!)} className="font-mono text-blue-300 hover:underline">
                  {top.root_txn_id}
                </button>
              ) : (
                "unknown"
              )}
              {top.root_txn_id_claimed && top.root_txn_id_claimed !== top.root_txn_id && (
                <span className="text-amber-300"> (agent said {top.root_txn_id_claimed}; corrected by the verifier)</span>
              )}
              {" · "}explains {session.findings_explained} finding(s) · confidence {top.confidence.toFixed(2)}
            </div>
            {!session.top_verified && (
              <p className="text-sm text-amber-300 mt-2">
                Not confirmed by a check. Treat this as a lead and review it yourself.
              </p>
            )}
          </div>

          <p className="text-sm text-gray-300">{report.summary}</p>

          <table className="w-full text-sm">
            <thead className="text-xs text-gray-400 text-left">
              <tr>
                <th className="py-1 pr-2">#</th>
                <th className="pr-3">Mechanism</th>
                <th className="pr-3">Verifier</th>
                <th className="pr-3 text-right">Explains</th>
                <th className="text-right">Conf.</th>
              </tr>
            </thead>
            <tbody>
              {report.hypotheses.map((h) => (
                <tr key={h.rank} className="border-t border-gray-800 align-top">
                  <td className="py-1.5 pr-2 text-gray-500">{h.rank}</td>
                  <td className="pr-3 font-mono text-xs pt-2">{h.mechanism}</td>
                  <td className="pr-3 py-1.5">
                    <Badge h={h} />
                    <div className="text-xs text-gray-500 mt-0.5 max-w-xs">{h.verification?.summary}</div>
                  </td>
                  <td className="pr-3 py-1.5 text-right">{h.verification?.explains ?? "-"}</td>
                  <td className="py-1.5 text-right">{h.confidence.toFixed(2)}</td>
                </tr>
              ))}
            </tbody>
          </table>

          {top.evidence.length > 0 && (
            <div>
              <div className="text-xs text-gray-400 mb-1">Evidence cited by the agent</div>
              <div className="flex flex-wrap gap-2">
                {top.evidence.map((e, i) => (
                  <button
                    key={i}
                    onClick={() => onJump(e.txn_id)}
                    title={e.note}
                    className="text-xs font-mono bg-gray-950 border border-gray-700 rounded px-2 py-1 hover:border-blue-500"
                  >
                    {e.source} L{e.line_no} {e.txn_id}
                  </button>
                ))}
              </div>
            </div>
          )}

          {(report.unexplained || report.where_to_look) && (
            <div className="grid sm:grid-cols-2 gap-3 text-sm">
              {report.where_to_look && (
                <div>
                  <div className="text-xs text-gray-400">Where to look</div>
                  <p className="text-gray-300">{report.where_to_look}</p>
                </div>
              )}
              {report.unexplained && (
                <div>
                  <div className="text-xs text-gray-400">Unexplained</div>
                  <p className="text-gray-300">{report.unexplained}</p>
                </div>
              )}
            </div>
          )}

          <div className="border-t border-gray-800 pt-4 space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium mr-2">3. Your verdict</span>
              <button
                onClick={() => onVerdict({ verdict: "accept", note: note || undefined })}
                disabled={busy}
                className="bg-green-700 hover:bg-green-600 disabled:bg-gray-700 text-white text-sm px-3 py-1.5 rounded-md"
              >
                Accept
              </button>
              <button
                onClick={() => {
                  setEditing((x) => !x);
                  setRoot(top.root_txn_id ?? "");
                }}
                disabled={busy}
                className="bg-blue-700 hover:bg-blue-600 disabled:bg-gray-700 text-white text-sm px-3 py-1.5 rounded-md"
              >
                Edit
              </button>
              <button
                onClick={() => onVerdict({ verdict: "reject", note: note || undefined })}
                disabled={busy}
                className="bg-red-800 hover:bg-red-700 disabled:bg-gray-700 text-white text-sm px-3 py-1.5 rounded-md"
              >
                Reject
              </button>
              <button
                onClick={download}
                className="ml-auto text-sm text-gray-300 border border-gray-700 hover:border-gray-500 px-3 py-1.5 rounded-md"
              >
                Download report (.md)
              </button>
            </div>
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Optional note for the label (why you agree or disagree)"
              className="w-full bg-gray-950 border border-gray-700 rounded px-3 py-1.5 text-sm"
            />
            {editing && (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <select
                  value={mech}
                  onChange={(e) => setMech(e.target.value)}
                  className="bg-gray-950 border border-gray-700 rounded px-2 py-1.5"
                >
                  {[...MECHANISMS, "OTHER"].map((m) => (
                    <option key={m}>{m}</option>
                  ))}
                </select>
                <input
                  value={root}
                  onChange={(e) => setRoot(e.target.value)}
                  placeholder="Root txn, e.g. TXN0017"
                  className="w-44 bg-gray-950 border border-gray-700 rounded px-2 py-1.5 font-mono"
                />
                <button
                  onClick={() => {
                    onVerdict({ verdict: "edit", mechanism: mech, root_txn_id: root || undefined, note: note || undefined });
                    setEditing(false);
                  }}
                  disabled={busy}
                  className="bg-blue-700 hover:bg-blue-600 disabled:bg-gray-700 text-white px-3 py-1.5 rounded-md"
                >
                  Save correction
                </button>
              </div>
            )}
            {session.status !== "pending_review" && (
              <p className="text-xs text-gray-400">
                Saved as {session.status}
                {session.final_mechanism ? ` (${session.final_mechanism})` : ""}. Verdicts are appended to the label
                file used to grow the eval set.
              </p>
            )}
          </div>
        </>
      )}
    </section>
  );
}
