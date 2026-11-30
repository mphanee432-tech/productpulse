"use client";

import { useQuery } from "@tanstack/react-query";
import {
  ArrowRight,
  BarChart3,
  Loader2,
  MessageSquareText,
  Search,
  TrendingUp,
} from "lucide-react";
import Link from "next/link";
import { useAuth } from "@/components/auth-provider";
import { ChurnTrendChart } from "@/components/churn-trend-chart";
import { useWorkspace } from "@/components/workspace-shell";
import { fetchWorkspaceMetrics } from "@/lib/api";

export default function WorkspaceOverviewPage() {
  const { accessToken } = useAuth();
  const { workspaceId, workspace } = useWorkspace();

  const metricsQuery = useQuery({
    queryKey: ["workspace-metrics", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceMetrics(workspaceId, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const metrics = metricsQuery.data;
  const hasSeededData = (metrics?.kpis.total_support_tickets ?? 0) > 0;
  const churnDelta =
    metrics !== undefined
      ? metrics.kpis.enterprise_churn_nov_pct - metrics.kpis.enterprise_churn_oct_pct
      : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Product Overview</h1>
          <p className="text-sm text-slate-500">
            Governed read-only SQL metrics isolated to{" "}
            <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
          </p>
        </div>
        <Link
          href={`/workspace/${workspaceId}/investigations`}
          className="inline-flex items-center gap-2 rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white transition hover:bg-slate-800"
        >
          <Search className="h-3.5 w-3.5" />
          Start Investigation
          <ArrowRight className="h-3.5 w-3.5" />
        </Link>
      </div>

      {metricsQuery.isLoading && (
        <div className="flex items-center gap-2.5 rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-600">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
          Loading workspace metrics...
        </div>
      )}

      {metricsQuery.isError && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-800">
          <p className="font-semibold">Unable to load workspace metrics</p>
          <p className="mt-1 text-xs">{metricsQuery.error.message}</p>
        </div>
      )}

      {metrics && !hasSeededData && (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
          <p className="text-sm font-semibold text-slate-900">
            No metrics or support tickets ingested yet for this workspace
          </p>
          <p className="mt-1.5 text-xs text-slate-500">
            {workspace?.workspace_type === "synthetic"
              ? "Click 'Seed / Verify Demo Data' in the top bar to populate the TaskFlow Scenario S01 dataset."
              : "Connect CSV uploads or GitHub issues in Data Sources to index real-world customer feedback."}
          </p>
          <div className="mt-4 flex justify-center gap-3">
            <Link
              href={`/workspace/${workspaceId}/sources`}
              className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              Open Data Sources
            </Link>
          </div>
        </div>
      )}

      {metrics && hasSeededData && (
        <>
          <div className="grid gap-4 md:grid-cols-3">
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
              <div className="flex items-center justify-between">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Enterprise Churn (Nov 2026)
                </p>
                <TrendingUp className="h-4 w-4 text-rose-600" />
              </div>
              <p className="mt-2 text-3xl font-bold text-slate-900">
                {metrics.kpis.enterprise_churn_nov_pct.toFixed(2)}%
              </p>
              <p className="mt-1 text-xs text-rose-600">
                {churnDelta !== null && churnDelta >= 0 ? "+" : ""}
                {churnDelta?.toFixed(2)} pts vs Oct 2026 (
                {metrics.kpis.enterprise_churn_oct_pct.toFixed(2)}%)
              </p>
              <p className="mt-3 text-[11px] font-medium text-slate-400">
                provenance: {metrics.provenance}
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
              <div className="flex items-center justify-between">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Enterprise MRR (Nov 2026)
                </p>
                <BarChart3 className="h-4 w-4 text-indigo-600" />
              </div>
              <p className="mt-2 text-3xl font-bold text-slate-900">
                ${metrics.kpis.enterprise_mrr_nov_usd.toLocaleString("en-US")}
              </p>
              <p className="mt-1 text-xs text-slate-500">
                Overall active MRR: ${metrics.kpis.overall_mrr_nov_usd.toLocaleString("en-US")}
              </p>
              <p className="mt-3 text-[11px] font-medium text-slate-400">
                provenance: {metrics.provenance}
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
              <div className="flex items-center justify-between">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Enterprise Performance Tickets
                </p>
                <MessageSquareText className="h-4 w-4 text-amber-600" />
              </div>
              <p className="mt-2 text-3xl font-bold text-slate-900">
                {metrics.kpis.enterprise_performance_tickets}
              </p>
              <p className="mt-1 text-xs text-slate-500">
                Out of {metrics.kpis.total_support_tickets} total support tickets
              </p>
              <p className="mt-3 text-[11px] font-medium text-slate-400">
                provenance: {metrics.provenance}
              </p>
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">
                  Monthly Logo Churn Trend (2026-08 to 2026-11)
                </h2>
                <p className="text-xs text-slate-500">
                  Enterprise segment vs overall workspace churn rate.
                </p>
              </div>
              <span className="rounded bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                {workspace?.workspace_type === "real_world" ? "Real-World" : "Synthetic Data"}
              </span>
            </div>
            <ChurnTrendChart data={metrics.churn_trend} />
          </div>
        </>
      )}
    </div>
  );
}
