"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  Layers,
  Loader2,
  Lock,
  Minus,
  Sparkles,
  TrendingUp,
} from "lucide-react";
import { useState } from "react";
import {
  fetchFeedbackClusters,
  fetchFeedbackTrends,
  generateWorkspaceJtbdApi,
  type JtbdInsightsResponse,
} from "@/lib/api";

interface CustomerIntelligencePanelsProps {
  workspaceId: string;
  accessToken: string;
  role: string;
}

type InsightTab = "clusters" | "trends" | "jtbd";

export function CustomerIntelligencePanels({
  workspaceId,
  accessToken,
  role,
}: CustomerIntelligencePanelsProps) {
  const [activeTab, setActiveTab] = useState<InsightTab>("clusters");
  const [windowDays, setWindowDays] = useState<number>(30);
  const [jtbdFocus, setJtbdFocus] = useState<string>("");
  const [jtbdResult, setJtbdResult] = useState<JtbdInsightsResponse | null>(null);

  const canMutate = role === "admin" || role === "pm";

  const clustersQuery = useQuery({
    queryKey: ["feedback-clusters", workspaceId],
    queryFn: ({ signal }) => fetchFeedbackClusters(workspaceId, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId && activeTab === "clusters"),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const trendsQuery = useQuery({
    queryKey: ["feedback-trends", workspaceId, windowDays],
    queryFn: ({ signal }) => fetchFeedbackTrends(workspaceId, windowDays, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId && activeTab === "trends"),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const jtbdMutation = useMutation({
    mutationFn: () =>
      generateWorkspaceJtbdApi(workspaceId, jtbdFocus.trim() || undefined, accessToken),
    onSuccess: (data) => setJtbdResult(data),
  });

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">
            Advanced Customer Intelligence (V3)
          </h2>
          <p className="text-xs text-slate-500">
            Semantic feedback clustering, period-over-period trends, and evidence-grounded JTBD
            insights.
          </p>
        </div>
        <div className="flex items-center gap-1.5 rounded-lg bg-slate-100 p-1">
          {(
            [
              { id: "clusters", label: "Semantic Clusters", icon: Layers },
              { id: "trends", label: "Period Trends", icon: TrendingUp },
              { id: "jtbd", label: "JTBD & Problems", icon: Sparkles },
            ] as const
          ).map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition ${
                  active
                    ? "bg-white text-indigo-700 shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                {tab.label}
              </button>
            );
          })}
        </div>
      </div>

      {/* FR-019: Semantic Clusters */}
      {activeTab === "clusters" && (
        <div className="mt-4 space-y-4">
          {clustersQuery.isLoading ? (
            <div className="flex items-center gap-2 text-xs text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
              Computing semantic cosine clusters...
            </div>
          ) : clustersQuery.isError ? (
            <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
              {clustersQuery.error instanceof Error
                ? clustersQuery.error.message
                : "Failed to load clusters."}
            </div>
          ) : clustersQuery.data ? (
            <>
              <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
                <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 font-medium text-indigo-700">
                  Method: {clustersQuery.data.method}
                </span>
                <span>
                  Clustered: <strong>{clustersQuery.data.clustered_count}</strong> /{" "}
                  {clustersQuery.data.total_records}
                </span>
                <span>
                  Unclustered Outliers: <strong>{clustersQuery.data.unclustered_count}</strong>
                </span>
              </div>

              {clustersQuery.data.clusters.length === 0 ? (
                <p className="text-xs text-slate-500">
                  No multi-record semantic clusters met the similarity threshold; all records are
                  preserved in the unclustered bucket below.
                </p>
              ) : (
                <div className="grid gap-3 md:grid-cols-2">
                  {clustersQuery.data.clusters.map((cluster) => (
                    <div
                      key={cluster.cluster_id}
                      className="rounded-lg border border-slate-200 bg-slate-50/60 p-3.5"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <h3 className="text-xs font-semibold text-slate-900">{cluster.label}</h3>
                        <span className="shrink-0 rounded bg-indigo-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-800">
                          {cluster.member_count} items · sim{" "}
                          {cluster.avg_cosine_similarity.toFixed(2)}
                        </span>
                      </div>
                      <ul className="mt-2 space-y-1 text-[11px] text-slate-600">
                        {cluster.members.slice(0, 5).map((m) => (
                          <li key={m.id} className="truncate">
                            • <span className="font-medium text-slate-800">{m.subject}</span>{" "}
                            <span className="text-slate-400">({m.segment})</span>
                          </li>
                        ))}
                        {cluster.members.length > 5 && (
                          <li className="text-[10px] text-slate-400">
                            +{cluster.members.length - 5} more member record(s)
                          </li>
                        )}
                      </ul>
                    </div>
                  ))}
                </div>
              )}

              {clustersQuery.data.unclustered_items.length > 0 && (
                <div className="rounded-lg border border-dashed border-slate-300 bg-slate-50/40 p-3">
                  <p className="text-[11px] font-semibold text-slate-700">
                    Unclustered Outliers ({clustersQuery.data.unclustered_items.length}) — not
                    forcibly grouped
                  </p>
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {clustersQuery.data.unclustered_items.slice(0, 12).map((u) => (
                      <span
                        key={u.id}
                        className="rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-600"
                      >
                        {u.subject}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </>
          ) : null}
        </div>
      )}

      {/* FR-024: Period-over-Period Trends */}
      {activeTab === "trends" && (
        <div className="mt-4 space-y-4">
          <div className="flex items-center gap-2 text-xs">
            <span className="font-medium text-slate-600">Rolling Window:</span>
            {[7, 30, 90].map((d) => (
              <button
                key={d}
                type="button"
                onClick={() => setWindowDays(d)}
                className={`rounded-md border px-2.5 py-1 text-xs font-medium ${
                  windowDays === d
                    ? "border-indigo-600 bg-indigo-600 text-white"
                    : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                }`}
              >
                {d}d
              </button>
            ))}
          </div>

          {trendsQuery.isLoading ? (
            <div className="flex items-center gap-2 text-xs text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
              Calculating deterministic period-over-period trends...
            </div>
          ) : trendsQuery.data ? (
            <>
              <div className="grid gap-3 sm:grid-cols-3">
                <div className="rounded-lg border border-slate-200 p-3">
                  <p className="text-[11px] font-semibold uppercase text-slate-500">
                    Current {trendsQuery.data.window_days}d Volume
                  </p>
                  <p className="mt-1 text-xl font-bold text-slate-900">
                    {trendsQuery.data.current_window_count}
                  </p>
                  <p className="text-[11px] text-slate-500">
                    Prev: {trendsQuery.data.previous_window_count} (
                    {trendsQuery.data.volume_delta >= 0 ? "+" : ""}
                    {trendsQuery.data.volume_delta}
                    {trendsQuery.data.volume_pct_change !== null
                      ? `, ${trendsQuery.data.volume_pct_change}%`
                      : ", N/A baseline"}
                    )
                  </p>
                </div>
                <div className="rounded-lg border border-slate-200 p-3">
                  <p className="text-[11px] font-semibold uppercase text-slate-500">
                    Negative Sentiment Share
                  </p>
                  <p className="mt-1 text-xl font-bold text-slate-900">
                    {trendsQuery.data.negative_share_current !== null
                      ? `${(trendsQuery.data.negative_share_current * 100).toFixed(1)}%`
                      : "N/A"}
                  </p>
                  <p className="text-[11px] text-slate-500">
                    Prev:{" "}
                    {trendsQuery.data.negative_share_previous !== null
                      ? `${(trendsQuery.data.negative_share_previous * 100).toFixed(1)}%`
                      : "N/A"}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-200 p-3">
                  <p className="text-[11px] font-semibold uppercase text-slate-500">
                    Tracked Categories
                  </p>
                  <p className="mt-1 text-xl font-bold text-slate-900">
                    {trendsQuery.data.category_trends.length}
                  </p>
                  <p className="text-[11px] text-slate-500">Zero-baseline safe deltas</p>
                </div>
              </div>

              {trendsQuery.data.category_trends.length > 0 && (
                <div className="overflow-x-auto rounded-lg border border-slate-200">
                  <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                    <thead className="bg-slate-50 text-slate-500">
                      <tr>
                        <th className="px-3 py-2 font-medium">Category</th>
                        <th className="px-3 py-2 font-medium">Current</th>
                        <th className="px-3 py-2 font-medium">Previous</th>
                        <th className="px-3 py-2 font-medium">Delta</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {trendsQuery.data.category_trends.map((ct) => (
                        <tr key={ct.category}>
                          <td className="px-3 py-2 font-medium text-slate-800">{ct.category}</td>
                          <td className="px-3 py-2">{ct.current_count}</td>
                          <td className="px-3 py-2 text-slate-500">{ct.previous_count}</td>
                          <td className="px-3 py-2">
                            <span
                              className={`inline-flex items-center gap-0.5 font-medium ${
                                ct.direction === "up"
                                  ? "text-amber-700"
                                  : ct.direction === "down"
                                    ? "text-emerald-700"
                                    : "text-slate-500"
                              }`}
                            >
                              {ct.direction === "up" && <ArrowUpRight className="h-3.5 w-3.5" />}
                              {ct.direction === "down" && <ArrowDownRight className="h-3.5 w-3.5" />}
                              {ct.direction === "flat" && <Minus className="h-3.5 w-3.5" />}
                              {ct.delta >= 0 ? `+${ct.delta}` : ct.delta}
                              {ct.pct_change !== null ? ` (${ct.pct_change}%)` : ""}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          ) : null}
        </div>
      )}

      {/* FR-025: JTBD & Problem Statements */}
      {activeTab === "jtbd" && (
        <div className="mt-4 space-y-4">
          {!canMutate ? (
            <div className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
              <Lock className="h-4 w-4 shrink-0 text-slate-400" />
              Synthesizing JTBD & Problem Statements requires Admin or PM role (current: {role}).
            </div>
          ) : (
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                value={jtbdFocus}
                onChange={(e) => setJtbdFocus(e.target.value)}
                placeholder="Optional focus (e.g., onboarding, enterprise SSO, reporting)..."
                className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none"
              />
              <button
                type="button"
                disabled={jtbdMutation.isPending}
                onClick={() => jtbdMutation.mutate()}
                className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
              >
                {jtbdMutation.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5" />
                )}
                {jtbdMutation.isPending ? "Synthesizing..." : "Generate JTBD Insights"}
              </button>
            </div>
          )}

          {jtbdMutation.isError && (
            <div className="flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              {jtbdMutation.error instanceof Error
                ? jtbdMutation.error.message
                : "JTBD generation failed."}
            </div>
          )}

          {jtbdResult && (
            <div className="space-y-3">
              {jtbdResult.insights.map((ins, idx) => (
                <div
                  key={`${ins.affected_segment}-${idx}`}
                  className="rounded-lg border border-slate-200 bg-slate-50/50 p-4 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-[10px] font-semibold text-indigo-800">
                      JTBD · {ins.affected_segment}
                    </span>
                    <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                      Observed Refs: {ins.observed_evidence_refs.length}
                    </span>
                    <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                      AI Hypothesis
                    </span>
                  </div>
                  <p className="mt-2 font-semibold text-slate-900">{ins.job_statement}</p>
                  <p className="mt-1 text-slate-600">{ins.problem_statement}</p>
                  {ins.observed_evidence_refs.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1">
                      {ins.observed_evidence_refs.map((ref) => (
                        <code
                          key={ref}
                          className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-800"
                        >
                          {ref}
                        </code>
                      ))}
                    </div>
                  )}
                  {ins.ai_interpretations.length > 0 && (
                    <div className="mt-2 rounded bg-amber-50/60 p-2 text-[11px] text-amber-900">
                      <span className="font-semibold">AI Interpretation:</span>{" "}
                      {ins.ai_interpretations.join(" • ")}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
