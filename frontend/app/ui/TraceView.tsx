"use client";

import { useMemo, useState } from "react";
import type { TraceEvent, TraceRow } from "../lib/api";

const CONTEXT = 2;
const FIELD_KEYS = ["addr", "data", "mode", "state"] as const;

function differs(row: TraceRow, key: keyof TraceEvent): boolean {
  return !!row.rtl && !!row.tlm && row.rtl[key] !== row.tlm[key];
}

function Cell({ row, side }: { row: TraceRow; side: "rtl" | "tlm" }) {
  const ev = row[side];
  if (!ev) {
    return (
      <td className="px-2 py-1 text-red-400/80 italic" colSpan={3}>
        {row.kind === "annotation" ? "" : `missing in ${side.toUpperCase()}`}
      </td>
    );
  }
  // small timing differences are normal model noise; highlight only reported timing mismatches
  const timeClass = row.mismatches.includes("TIMING_MISMATCH") ? "text-amber-300 font-semibold" : "text-gray-500";
  return (
    <>
      <td className={`px-2 py-1 tabular-nums ${timeClass}`}>{ev.t_ns}</td>
      <td className={`px-2 py-1 ${ev.event_type === "ANNOTATION" ? "text-gray-500" : "text-gray-300"}`}>
        {ev.event_type}
      </td>
      <td className="px-2 py-1 text-gray-300">
        {ev.event_type === "ANNOTATION"
          ? `${ev.note ?? ""} `
          : FIELD_KEYS.filter((k) => ev[k] !== undefined).map((k) => (
              <span key={k} className={differs(row, k) ? "text-amber-300 font-semibold" : ""}>
                {k}={ev[k]}{" "}
              </span>
            ))}
        <span className="text-gray-600">L{ev.line_no}</span>
      </td>
    </>
  );
}

export default function TraceView({
  rows,
  focusTxn,
  onFocus,
}: {
  rows: TraceRow[];
  focusTxn: string | null;
  onFocus: (txnId: string) => void;
}) {
  const [onlyMismatches, setOnlyMismatches] = useState(true);
  const [typeFilter, setTypeFilter] = useState<string | null>(null);
  const [hideAnnotations, setHideAnnotations] = useState(false);

  const types = useMemo(() => [...new Set(rows.flatMap((r) => r.mismatches))].sort(), [rows]);

  const visible = useMemo(() => {
    const isHit = (r: TraceRow) =>
      r.mismatches.length > 0 && (!typeFilter || r.mismatches.includes(typeFilter));
    const base = hideAnnotations ? rows.filter((r) => r.kind !== "annotation") : rows;
    if (!onlyMismatches) return base.map((r) => ({ row: r, gap: false }));
    const keep = new Set<number>();
    base.forEach((r, i) => {
      if (isHit(r) || r.txn_id === focusTxn) {
        for (let j = Math.max(0, i - CONTEXT); j <= Math.min(base.length - 1, i + CONTEXT); j++) keep.add(j);
      }
    });
    const out: { row: TraceRow; gap: boolean }[] = [];
    let last = -1;
    [...keep].sort((a, b) => a - b).forEach((i) => {
      out.push({ row: base[i], gap: last !== -1 && i !== last + 1 });
      last = i;
    });
    return out;
  }, [rows, onlyMismatches, typeFilter, hideAnnotations, focusTxn]);

  return (
    <section className="bg-gray-900 border border-gray-800 rounded-lg p-4">
      <div className="flex flex-wrap items-center gap-3 mb-3">
        <h2 className="font-semibold mr-auto">Side-by-side trace</h2>
        <label className="flex items-center gap-1.5 text-sm text-gray-400">
          <input type="checkbox" checked={onlyMismatches} onChange={(e) => setOnlyMismatches(e.target.checked)} />
          Mismatches and context only
        </label>
        <label className="flex items-center gap-1.5 text-sm text-gray-400">
          <input type="checkbox" checked={hideAnnotations} onChange={(e) => setHideAnnotations(e.target.checked)} />
          Hide annotations
        </label>
        <select
          value={typeFilter ?? ""}
          onChange={(e) => setTypeFilter(e.target.value || null)}
          className="bg-gray-950 border border-gray-700 rounded px-2 py-1 text-sm"
        >
          <option value="">All mismatch types</option>
          {types.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
      </div>
      <div className="overflow-auto max-h-[560px] border border-gray-800 rounded">
        <table className="w-full text-xs font-mono border-collapse">
          <thead className="sticky top-0 bg-gray-950 text-gray-400 text-left">
            <tr>
              <th className="px-2 py-1.5">Txn</th>
              <th className="px-2 py-1.5 border-l border-gray-800" colSpan={3}>
                RTL (reference)
              </th>
              <th className="px-2 py-1.5 border-l border-gray-800" colSpan={3}>
                TLM (model)
              </th>
              <th className="px-2 py-1.5 border-l border-gray-800">Mismatch</th>
            </tr>
          </thead>
          <tbody>
            {visible.map(({ row, gap }, i) => {
              const hit = row.mismatches.length > 0;
              const focused = row.txn_id === focusTxn && row.kind !== "annotation";
              return (
                <tr
                  key={`${row.txn_id}-${row.t_ns}-${i}`}
                  id={focused ? `txn-${row.txn_id}` : undefined}
                  className={`border-t ${gap ? "border-t-gray-600 border-dashed" : "border-gray-800/60"} ${
                    focused ? "bg-blue-900/40" : hit ? "bg-red-950/40" : ""
                  }`}
                >
                  <td className="px-2 py-1">
                    {row.kind === "annotation" ? (
                      <span className="text-gray-600">note</span>
                    ) : (
                      <button onClick={() => onFocus(row.txn_id)} className="text-blue-300 hover:underline">
                        {row.txn_id}
                      </button>
                    )}
                  </td>
                  <Cell row={row} side="rtl" />
                  <Cell row={row} side="tlm" />
                  <td className="px-2 py-1 text-red-300">{row.mismatches.join(", ")}</td>
                </tr>
              );
            })}
            {visible.length === 0 && (
              <tr>
                <td colSpan={8} className="px-2 py-6 text-center text-gray-500">
                  Nothing to show with these filters.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-gray-500 mt-2">
        {visible.length} of {rows.length} rows. Amber values differ between RTL and TLM (timestamps only when beyond the timing threshold). Click a transaction to focus it.
      </p>
    </section>
  );
}
