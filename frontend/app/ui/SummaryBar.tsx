import type { ScenarioSummary } from "../lib/api";

export default function SummaryBar({
  summary,
  onJump,
}: {
  summary: ScenarioSummary;
  onJump: (txnId: string) => void;
}) {
  const fd = summary.first_divergence;
  return (
    <section className="grid gap-3 sm:grid-cols-[auto_1fr]">
      <div className="bg-gray-900 border border-gray-800 rounded-lg px-4 py-3">
        <div className="text-xs text-gray-400">Findings</div>
        <div className="text-2xl font-bold">{summary.total_findings}</div>
        <div className="text-xs text-gray-500">
          {summary.rtl_events} RTL / {summary.tlm_events} TLM events
        </div>
      </div>
      {fd ? (
        <div className="bg-amber-950/60 border border-amber-800 rounded-lg px-4 py-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-amber-400 font-medium">First divergence</span>
            {Object.entries(summary.findings_by_type).map(([t, n]) => (
              <span key={t} className="bg-gray-900/70 rounded px-2 py-0.5 text-gray-300 font-mono">
                {t} x{n}
              </span>
            ))}
          </div>
          <div className="mt-1 font-mono text-sm">
            <span className="text-amber-300">{fd.mismatch_type}</span> at t={fd.t_ns} ns on{" "}
            <button onClick={() => onJump(fd.txn_ids[0])} className="underline text-amber-200 hover:text-white">
              {fd.txn_ids[0]}
            </button>
          </div>
          <div className="text-sm text-gray-300 mt-1">{fd.description}</div>
        </div>
      ) : (
        <div className="bg-green-950/60 border border-green-800 text-green-300 rounded-lg px-4 py-3 flex items-center">
          No mismatches: the RTL and TLM traces match.
        </div>
      )}
    </section>
  );
}
