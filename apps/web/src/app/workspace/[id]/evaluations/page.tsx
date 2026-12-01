"use client";

import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Info,
  Loader2,
  Scale,
  Terminal,
  XCircle,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import { fetchWorkspaceEvaluations } from "@/lib/api";

function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) {
    return "—";
  }
  return `${(ms / 1000).toFixed(2)}s`;
}

export default function EvaluationsPage() {
  const { accessToken } = useAuth();
  const { workspaceId } = useWorkspace();

  const evalQuery = useQuery({
    queryKey: ["evaluations", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceEvaluations(workspaceId, accessToken ?? "", signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });

  if (evalQuery.isLoading) {
    return (
      <div className="flex items-center justify-center rounded-xl border border-slate-200 bg-white py-16 text-sm text-slate-500">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
        Loading evaluation scorecards...
      </div>
    );
  }

  if (evalQuery.isError || !evalQuery.data) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700">
        Failed to load evaluation reports. Please refresh.
      </div>
    );
  }

  const data = evalQuery.data;
  const v1 = data.v1_baseline;
  const v2 = data.v2_fr101_comparison;

  const v2ChartData = v2
    ? [
        {
          metric: "P50 Latency (s)",
          single_agent: Number(((v2.single_agent.p50_latency_ms ?? 0) / 1000).toFixed(2)),
          multi_agent: Number(((v2.multi_agent.p50_latency_ms ?? 0) / 1000).toFixed(2)),
        },
        {
          metric: "P95 Latency (s)",
          single_agent: Number(((v2.single_agent.p95_latency_ms ?? 0) / 1000).toFixed(2)),
          multi_agent: Number(((v2.multi_agent.p95_latency_ms ?? 0) / 1000).toFixed(2)),
        },
        {
          metric: "Avg LLM Calls",
          single_agent: v2.single_agent.avg_llm_calls_per_run,
          multi_agent: v2.multi_agent.avg_llm_calls_per_run,
        },
      ]
    : [];

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <div className="flex items-center gap-2">
          <ClipboardCheck className="h-5 w-5 text-indigo-600" />
          <h1 className="text-xl font-bold tracking-tight text-slate-900">AI Evaluations</h1>
        </div>
        <p className="mt-1 text-sm text-slate-600">
          Verified offline and live evaluation scorecards comparing single-agent and multi-agent
          architectures ({data.evidence_classification}).
        </p>
      </div>

      {/* Section 1: V1 50-Case Baseline Scorecard */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-base font-bold text-slate-900">
              V1 Single-Agent Baseline Scorecard (FR-100)
            </h2>
            {v1 && (
              <p className="mt-0.5 text-xs text-slate-500">
                Dataset <span className="font-mono">{v1.dataset_version}</span> · Mode{" "}
                <span className="font-mono">{v1.workflow_mode}</span> · Provider{" "}
                <span className="font-mono">
                  {v1.provider ?? "—"} / {v1.actual_model ?? "—"}
                </span>
              </p>
            )}
          </div>
          {v1 && (
            <span className="rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-800">
              {v1.passed_cases} / {v1.total_cases} Cases Passed
            </span>
          )}
        </div>

        {!v1 ? (
          <p className="text-xs text-slate-500">
            No V1 baseline artifact found on disk (`docs/evals/v1-baseline-results.json`).
          </p>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <p className="text-[11px] text-slate-500">SQL Accuracy</p>
                <p className="mt-0.5 text-xl font-bold text-emerald-700">
                  {v1.metrics.sql_accuracy_pct.toFixed(1)}%
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <p className="text-[11px] text-slate-500">Retrieval Recall@K</p>
                <p className="mt-0.5 text-xl font-bold text-emerald-700">
                  {v1.metrics.retrieval_recall_at_k_pct.toFixed(1)}%
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <p className="text-[11px] text-slate-500">Evidence Groundedness</p>
                <p className="mt-0.5 text-xl font-bold text-emerald-700">
                  {v1.metrics.evidence_groundedness_pct.toFixed(1)}%
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <p className="text-[11px] text-slate-500">Unauthorized Access</p>
                <p className="mt-0.5 text-xl font-bold text-emerald-700">
                  {v1.metrics.security_unauthorized_successes}
                </p>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <p className="text-[11px] text-slate-500">Simple P50 / P95</p>
                <p className="mt-0.5 text-lg font-bold text-slate-900">
                  {formatMs(v1.metrics.simple_query_p50_ms)} /{" "}
                  {formatMs(v1.metrics.simple_query_p95_ms)}
                </p>
              </div>
            </div>

            {/* Acceptance Gates Table */}
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 text-slate-500">
                    <th className="py-2 pr-3 font-semibold">Acceptance Gate</th>
                    <th className="py-2 pr-3 font-semibold">Target</th>
                    <th className="py-2 pr-3 font-semibold">Measured</th>
                    <th className="py-2 font-semibold">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {v1.acceptance_gates.map((gate) => (
                    <tr key={gate.gate_name}>
                      <td className="py-2 pr-3 font-medium text-slate-900">{gate.gate_name}</td>
                      <td className="py-2 pr-3 text-slate-600">{gate.target}</td>
                      <td className="py-2 pr-3 font-mono text-slate-800">{gate.actual}</td>
                      <td className="py-2">
                        {gate.passed ? (
                          <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-800">
                            <CheckCircle2 className="h-3 w-3" />
                            Passed
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                            <XCircle className="h-3 w-3" />
                            Dev Waiver
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      {/* Section 2: V2 FR-101 Single-Agent vs. Multi-Agent Comparison */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-base font-bold text-slate-900">
              V2 Architecture Comparison: Single-Agent vs. Multi-Agent (FR-101)
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              Head-to-head benchmark on the exact same 15 golden E2E cases (10 simple + 5 complex)
              using identical governed SQL &amp; Hybrid RAG tools.
            </p>
          </div>
          <span
            className={`rounded-full border px-3 py-1 text-xs font-semibold ${
              data.v2_comparison_status === "available"
                ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                : "border-amber-200 bg-amber-50 text-amber-800"
            }`}
          >
            {data.v2_comparison_status === "available"
              ? "Live Benchmark Available"
              : "Pending Live Run"}
          </span>
        </div>

        {data.v2_comparison_status === "pending_live_run" || !v2 ? (
          <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-4 text-xs text-amber-950">
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
              <div className="space-y-2">
                <p className="font-semibold">
                  Live V2 FR-101 comparison has not been executed yet (`pending_live_run`).
                </p>
                <p className="text-amber-900">
                  ProductPulse never displays fabricated benchmark numbers. Run the opt-in live
                  comparison against Supabase + Gemini to generate{" "}
                  <code className="rounded bg-white/80 px-1 py-0.5">
                    docs/evals/v2-fr101-comparison.json
                  </code>
                  :
                </p>
                <div className="flex items-center gap-2 rounded-lg bg-slate-900 px-3 py-2 font-mono text-[11px] text-slate-100">
                  <Terminal className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  <code className="overflow-x-auto">{data.v2_run_command}</code>
                </div>
              </div>
            </div>
          </div>
        ) : (
          <>
            {/* Head-to-Head Table */}
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 text-slate-500">
                    <th className="py-2 pr-3 font-semibold">Metric</th>
                    <th className="py-2 pr-3 font-semibold">single_agent</th>
                    <th className="py-2 pr-3 font-semibold">multi_agent</th>
                    <th className="py-2 font-semibold">Delta (multi − single)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 font-mono">
                  <tr>
                    <td className="py-2 pr-3 font-sans font-medium text-slate-900">Task Success</td>
                    <td className="py-2 pr-3">{v2.single_agent.task_success_rate_pct.toFixed(1)}%</td>
                    <td className="py-2 pr-3">{v2.multi_agent.task_success_rate_pct.toFixed(1)}%</td>
                    <td className="py-2">{v2.delta.task_success_rate_pp >= 0 ? "+" : ""}{v2.delta.task_success_rate_pp.toFixed(1)} pp</td>
                  </tr>
                  <tr>
                    <td className="py-2 pr-3 font-sans font-medium text-slate-900">Groundedness</td>
                    <td className="py-2 pr-3">{v2.single_agent.groundedness_pct.toFixed(1)}%</td>
                    <td className="py-2 pr-3">{v2.multi_agent.groundedness_pct.toFixed(1)}%</td>
                    <td className="py-2">{v2.delta.groundedness_pp >= 0 ? "+" : ""}{v2.delta.groundedness_pp.toFixed(1)} pp</td>
                  </tr>
                  <tr>
                    <td className="py-2 pr-3 font-sans font-medium text-slate-900">P50 / P95 Latency</td>
                    <td className="py-2 pr-3">
                      {formatMs(v2.single_agent.p50_latency_ms)} / {formatMs(v2.single_agent.p95_latency_ms)}
                    </td>
                    <td className="py-2 pr-3">
                      {formatMs(v2.multi_agent.p50_latency_ms)} / {formatMs(v2.multi_agent.p95_latency_ms)}
                    </td>
                    <td className="py-2">
                      {v2.delta.p50_latency_ms_delta !== null ? `${v2.delta.p50_latency_ms_delta} ms` : "—"}
                    </td>
                  </tr>
                  <tr>
                    <td className="py-2 pr-3 font-sans font-medium text-slate-900">Total LLM Calls</td>
                    <td className="py-2 pr-3">{v2.single_agent.total_llm_calls}</td>
                    <td className="py-2 pr-3">{v2.multi_agent.total_llm_calls}</td>
                    <td className="py-2">{v2.delta.llm_call_ratio ?? "—"}x</td>
                  </tr>
                  <tr>
                    <td className="py-2 pr-3 font-sans font-medium text-slate-900">Retries / Frozen Reused</td>
                    <td className="py-2 pr-3">
                      {v2.single_agent.total_retries} / {v2.single_agent.frozen_nodes_reused_total}
                    </td>
                    <td className="py-2 pr-3">
                      {v2.multi_agent.total_retries} / {v2.multi_agent.frozen_nodes_reused_total}
                    </td>
                    <td className="py-2">
                      {v2.delta.retries_delta} / {v2.delta.frozen_nodes_reused_delta}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            {/* Recharts Bar Comparison */}
            <div className="h-64 w-full pt-2">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={v2ChartData} margin={{ top: 10, right: 20, left: 0, bottom: 5 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                  <XAxis dataKey="metric" tick={{ fontSize: 11 }} />
                  <YAxis tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Legend wrapperStyle={{ fontSize: 12 }} />
                  <Bar dataKey="single_agent" name="single_agent" fill="#6366f1" radius={[4, 4, 0, 0]} />
                  <Bar dataKey="multi_agent" name="multi_agent" fill="#10b981" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>

            {/* Routing Recommendation */}
            <div className="rounded-lg border border-indigo-100 bg-indigo-50/60 p-3.5 text-xs text-indigo-950">
              <span className="font-semibold">Routing Recommendation:</span>{" "}
              {v2.routing_recommendation}
            </div>
          </>
        )}
      </section>

      {/* Section 3: Quality vs. Cost Trade-Off Summary (System Design Part 16.6) */}
      <section className="rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex items-center gap-2 text-sm font-bold text-slate-900">
          <Scale className="h-4 w-4 text-indigo-600" />
          Quality vs. Cost Trade-Off Policy (System Design Part 16.6)
        </div>
        <div className="mt-3 grid gap-3 text-xs text-slate-600 sm:grid-cols-3">
          <div className="rounded-lg border border-slate-100 bg-slate-50 p-3">
            <p className="font-semibold text-slate-900">Simple Lookups → Single-Agent</p>
            <p className="mt-1">
              Minimizes LLM calls and latency when a single governed SQL or feedback pass suffices.
            </p>
          </div>
          <div className="rounded-lg border border-slate-100 bg-slate-50 p-3">
            <p className="font-semibold text-slate-900">Cross-Domain &amp; Competitive → Multi-Agent</p>
            <p className="mt-1">
              Runs parallel Analytics, Feedback, and Market specialists with frozen-node caching on
              synthesis repair.
            </p>
          </div>
          <div className="rounded-lg border border-slate-100 bg-slate-50 p-3">
            <p className="font-semibold text-slate-900">Honest Free-Tier Cost Accounting</p>
            <p className="mt-1">
              Reports <code className="rounded bg-white px-1">unavailable_free_tier</code> whenever
              billed USD is absent, tracking LLM calls and token counts as observable proxies.
            </p>
          </div>
        </div>
        <div className="mt-3 flex items-center gap-1.5 text-[11px] text-slate-500">
          <Info className="h-3.5 w-3.5 shrink-0" />
          <span>
            All evaluation numbers above are loaded read-only from verified repository artifacts.
          </span>
        </div>
      </section>
    </div>
  );
}
