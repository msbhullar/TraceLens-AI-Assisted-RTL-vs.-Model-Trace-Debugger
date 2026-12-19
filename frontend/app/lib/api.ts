// Typed client for the TraceLens backend.

// Same-origin proxy (app/api/[...path]/route.ts) by default; set NEXT_PUBLIC_API_URL at build time to call a
// backend directly instead.
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";

export const MECHANISMS = [
  "CONSTANT_TIME_SHIFT",
  "BYTE_SWAP",
  "STALE_REGISTER",
  "STATE_SKIP",
  "DROPPED_RESPONSE",
] as const;

export interface FindingRef {
  mismatch_type: string;
  txn_ids: string[];
  description: string;
  t_ns: number | null;
}

export interface ScenarioSummary {
  scenario_id: string;
  name: string | null;
  rtl_events: number;
  tlm_events: number;
  time_range_ns: [number, number] | null;
  timing_threshold_ns: number;
  total_findings: number;
  findings_by_type: Record<string, number>;
  first_divergence: FindingRef | null;
}

export interface TraceEvent {
  source: "RTL" | "TLM";
  line_no: number | null;
  t_ns: number;
  txn_id: string;
  event_type: string;
  addr?: string;
  data?: string;
  mode?: string;
  state?: string;
  note?: string;
}

export interface TraceRow {
  kind: "pair" | "rtl_only" | "tlm_only" | "annotation";
  t_ns: number;
  txn_id: string;
  rtl: TraceEvent | null;
  tlm: TraceEvent | null;
  mismatches: string[];
}

export interface Evidence {
  source: "RTL" | "TLM";
  line_no: number;
  txn_id: string;
  note?: string;
}

export interface Verification {
  verified: boolean | null;
  check: string | null;
  summary: string;
  explains: number;
  root_ok: boolean | null;
  suggested_root_txn_id: string | null;
}

export interface Hypothesis {
  rank: number;
  original_rank?: number;
  cause: string;
  mechanism: string;
  root_txn_id: string | null;
  root_txn_id_claimed?: string | null;
  confidence: number;
  evidence: Evidence[];
  predicted_observation?: string;
  verification?: Verification;
}

export interface TriageReport {
  summary: string;
  hypotheses: Hypothesis[];
  unexplained?: string;
  where_to_look?: string;
}

export interface TriageSession {
  triage_id: string;
  scenario_id: string;
  provider: string;
  model: string;
  status: "pending_review" | "no_report" | "accepted" | "edited" | "rejected";
  report: TriageReport | null;
  stopped_reason: string;
  rounds: number;
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  seconds: number;
  citations: { total?: number; valid?: number; valid_rate?: number };
  top_verified: boolean;
  findings_explained: number;
  final_mechanism: string | null;
  verdict_note: string | null;
  markdown: string;
}

export interface BatchMember {
  scenario_id: string;
  name: string | null;
  how: "triaged" | "confirmed" | "clean" | "unconfirmed";
  root_txn_ids: string[];
  variants: string[];
  triage_id: string | null;
  coverage: number | null;
}

export interface BatchCluster {
  cluster_id: string;
  label: string;
  mechanisms: string[];
  size: number;
  members: BatchMember[];
  representative_triage_ids: string[];
  variants: Record<string, number>;
}

export interface BatchResult {
  batch_id: string;
  provider: string;
  model: string;
  scenarios: number;
  agent_runs: number;
  confirmed_in_code: number;
  seconds: number;
  clusters: BatchCluster[];
  markdown: string;
}

export interface RtlExample {
  name: string;
  model_bugs: string[];
}

export interface BatchInput {
  rtl_regression?: boolean;
  pairs?: { name: string; rtl_log: string; tlm_log: string }[];
  demo?: { tests: number; seed: number; jitter_ns: number };
  provider: string;
  model?: string;
  max_agent_runs?: number;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    });
  } catch {
    throw new Error(`Can't reach ${API_URL}. Is the frontend server running?`);
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    const detail = body?.detail;
    throw new Error(
      typeof detail === "string" ? detail : detail ? JSON.stringify(detail) : `Request failed (${res.status})`,
    );
  }
  return res.json() as Promise<T>;
}

export type ScenarioInput =
  | { rtl_log: string; tlm_log: string; name?: string; timing_threshold_ns?: number }
  | { example: string; timing_threshold_ns?: number }
  | { demo: { mechanisms: string[]; seed: number }; timing_threshold_ns?: number };

export const api = {
  createScenario: (body: ScenarioInput) =>
    request<ScenarioSummary>("/scenarios", { method: "POST", body: JSON.stringify(body) }),
  examples: () => request<{ simulator: string | null; examples: RtlExample[]; regression_tests: number }>("/examples"),
  scenario: (id: string) => request<ScenarioSummary>(`/scenarios/${id}`),
  getTriage: (id: string) => request<TriageSession>(`/triage/${id}`),
  batch: (body: BatchInput) => request<BatchResult>("/batches", { method: "POST", body: JSON.stringify(body) }),
  trace: (id: string) => request<{ total: number; rows: TraceRow[] }>(`/scenarios/${id}/trace`),
  triage: (body: { scenario_id: string; provider: string; model?: string; verify?: boolean }) =>
    request<TriageSession>("/triage", { method: "POST", body: JSON.stringify(body) }),
  verdict: (
    id: string,
    body: { verdict: "accept" | "edit" | "reject"; mechanism?: string; root_txn_id?: string; note?: string },
  ) => request<TriageSession>(`/triage/${id}/verdict`, { method: "POST", body: JSON.stringify(body) }),
};
