"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  BarChart3,
  BookOpen,
  ChevronDown,
  ChevronUp,
  Database,
  DollarSign,
  Info,
  Loader2,
  MessageSquareText,
  Search,
  ShieldCheck,
  TrendingDown,
  Users,
} from "lucide-react";
import Link from "next/link";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import { fetchWorkspaceAnalytics } from "@/lib/api";

function formatCurrency(value: number | null): string {
  if (value === null) return "Unavailable";
  return `$${value.toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

function formatPct(value: number | null): string {
  if (value === null) return "Unavailable";
  return `${value.toFixed(2)}%`;
}

function formatSegment(raw: string): string {
  return raw
    .split("_")
    .map((p) => (p.length > 0 ? p[0].toUpperCase() + p.slice(1) : ""))
    .join(" ");
}

export default function WorkspaceAnalyticsPage() {
  const { accessToken } = useAuth();
  const { workspace, workspaceId } = useWorkspace();

  const [periodMonth, setPeriodMonth] = useState<string>("");
  const [segment, setSegment] = useState<string>("");
  const [dictionaryOpen, setDictionaryOpen] = useState<boolean>(false);

  const analyticsQuery = useQuery({
    queryKey: ["analytics", workspaceId, periodMonth, segment],
    queryFn: ({ signal }) =>
      fetchWorkspaceAnalytics(
        workspaceId,
        {
          periodMonth: periodMonth || undefined,
          segment: segment || undefined,
        },
        accessToken,
        signal,
      ),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const data = analyticsQuery.data;

  return (
    <div className="space-y-6">
      {/* Header & Controls */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900">Product Analytics</h1>
            {data && (
              <span
                className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                  data.provenance === "synthetic"
                    ? "bg-amber-50 text-amber-700"
                    : data.provenance === "real_world"
                      ? "bg-emerald-50 text-emerald-700"
                      : "bg-slate-100 text-slate-600"
                }`}
              >
                {data.provenance === "synthetic"
                  ? "Synthetic Dataset"
                  : data.provenance === "real_world"
                    ? "Real-World"
                    : "Metrics Unavailable"}
              </span>
            )}
          </div>
          <p className="text-sm text-slate-500">
            Governed read-only business metrics for{" "}
            <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {data?.has_business_metrics && (
            <>
              <select
                aria-label="Period month"
                value={periodMonth || data.selected_period || ""}
                onChange={(e) => setPeriodMonth(e.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-800 focus:border-indigo-500 focus:outline-none"
              >
                {data.available_periods.map((p) => (
                  <option key={p} value={p}>
                    Period: {p}
                  </option>
                ))}
              </select>

              <select
                aria-label="Customer segment"
                value={segment}
                onChange={(e) => setSegment(e.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-800 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">All Segments</option>
                {data.available_segments.map((seg) => (
                  <option key={seg} value={seg}>
                    {formatSegment(seg)}
                  </option>
                ))}
              </select>
            </>
          )}

          <Link
            href={`/workspace/${workspaceId}/investigations`}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-slate-800"
          >
            <Search className="h-3.5 w-3.5" />
            Start Investigation
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>

      {analyticsQuery.isLoading && (
        <div className="flex items-center gap-2.5 rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-600">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
          Computing governed product analytics...
        </div>
      )}

      {analyticsQuery.isError && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-800">
          <p className="font-semibold">Unable to load product analytics</p>
          <p className="mt-1 text-xs">{analyticsQuery.error.message}</p>
        </div>
      )}

      {/* Explicit Unavailable State for Public / Feedback-Only Workspaces */}
      {data && !data.has_business_metrics && (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
          <BarChart3 className="mx-auto h-8 w-8 text-slate-400" />
          <h2 className="mt-3 text-base font-semibold text-slate-900">
            Private Business Metrics Unavailable
          </h2>
          <p className="mx-auto mt-1.5 max-w-xl text-xs leading-relaxed text-slate-500">
            This workspace has no private subscription, revenue, or product usage event tables
            (for example, public GitHub or feedback-only workspaces). Per ProductPulse AI
            governance, revenue and churn figures are never fabricated.
          </p>
          <div className="mt-5 flex flex-wrap justify-center gap-3">
            <Link
              href={`/workspace/${workspaceId}/customers`}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
            >
              <MessageSquareText className="h-3.5 w-3.5" />
              Open Customer Intelligence
            </Link>
            <Link
              href={`/workspace/${workspaceId}/sources`}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              <Database className="h-3.5 w-3.5" />
              Manage Data Sources
            </Link>
          </div>
        </div>
      )}

      {data && data.has_business_metrics && (
        <>
          {/* Headline KPI Strip */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                <span>Active MRR</span>
                <DollarSign className="h-4 w-4 text-indigo-600" />
              </div>
              <p className="mt-2 text-2xl font-bold text-slate-900">
                {formatCurrency(data.kpis.mrr)}
              </p>
              <p className="mt-1 text-[11px] text-slate-500">
                {data.kpis.mrr_delta_pct !== null
                  ? `${data.kpis.mrr_delta_pct >= 0 ? "+" : ""}${data.kpis.mrr_delta_pct.toFixed(2)}% MoM`
                  : "MoM delta unavailable"}
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                <span>Annualized ARR</span>
                <BarChart3 className="h-4 w-4 text-sky-600" />
              </div>
              <p className="mt-2 text-2xl font-bold text-slate-900">
                {formatCurrency(data.kpis.arr)}
              </p>
              <p className="mt-1 text-[11px] text-slate-500">Run-rate (MRR × 12)</p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                <span>Logo Churn</span>
                <TrendingDown className="h-4 w-4 text-rose-600" />
              </div>
              <p className="mt-2 text-2xl font-bold text-slate-900">
                {formatPct(data.kpis.logo_churn_pct)}
              </p>
              <p className="mt-1 text-[11px] text-slate-500">
                {data.kpis.churned_accounts ?? 0} of {data.kpis.eligible_accounts ?? 0} eligible
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                <span>Retention</span>
                <ShieldCheck className="h-4 w-4 text-emerald-600" />
              </div>
              <p className="mt-2 text-2xl font-bold text-slate-900">
                {formatPct(data.kpis.customer_retention_pct)}
              </p>
              <p className="mt-1 text-[11px] text-slate-500">100% − Logo Churn</p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                <span>Active Accounts</span>
                <Users className="h-4 w-4 text-slate-600" />
              </div>
              <p className="mt-2 text-2xl font-bold text-slate-900">
                {data.kpis.active_accounts ?? "Unavailable"}
              </p>
              <p className="mt-1 text-[11px] text-slate-500">
                Period: {data.selected_period ?? "N/A"}
              </p>
            </div>
          </div>

          {/* Charts Row */}
          <div className="grid gap-5 lg:grid-cols-2">
            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
              <h2 className="text-sm font-semibold text-slate-900">
                Monthly Logo Churn & Enterprise Churn (%)
              </h2>
              <p className="text-xs text-slate-500">
                Governed monthly churn trend across all available subscription periods.
              </p>
              <div className="mt-4 h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={data.monthly_trends}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="period_month" tick={{ fontSize: 11 }} />
                    <YAxis unit="%" tick={{ fontSize: 11 }} />
                    <Tooltip />
                    <Legend wrapperStyle={{ fontSize: 11 }} />
                    <Line
                      type="monotone"
                      dataKey="overall_churn_pct"
                      name="Selected Scope Churn %"
                      stroke="#4f46e5"
                      strokeWidth={2}
                      dot={{ r: 3 }}
                    />
                    <Line
                      type="monotone"
                      dataKey="enterprise_churn_pct"
                      name="Enterprise Churn %"
                      stroke="#e11d48"
                      strokeWidth={2}
                      dot={{ r: 3 }}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </section>

            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
              <h2 className="text-sm font-semibold text-slate-900">
                Monthly Recurring Revenue (USD)
              </h2>
              <p className="text-xs text-slate-500">
                Active subscription MRR by period ({segment ? formatSegment(segment) : "All Segments"}).
              </p>
              <div className="mt-4 h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={data.monthly_trends}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="period_month" tick={{ fontSize: 11 }} />
                    <YAxis tick={{ fontSize: 11 }} />
                    <Tooltip />
                    <Legend wrapperStyle={{ fontSize: 11 }} />
                    <Bar dataKey="mrr" name="Active MRR ($)" fill="#4f46e5" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </section>
          </div>

          {/* Segment Comparison Table */}
          <section className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <div className="border-b border-slate-200 px-5 py-3.5">
              <h2 className="text-sm font-semibold text-slate-900">
                Segment Comparison ({data.selected_period})
              </h2>
            </div>
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                <thead className="bg-slate-50 text-slate-500">
                  <tr>
                    <th className="px-5 py-2.5 font-medium">Segment</th>
                    <th className="px-4 py-2.5 font-medium">Active Accounts</th>
                    <th className="px-4 py-2.5 font-medium">Churned</th>
                    <th className="px-4 py-2.5 font-medium">MRR</th>
                    <th className="px-4 py-2.5 font-medium">ARR</th>
                    <th className="px-4 py-2.5 font-medium">Logo Churn</th>
                    <th className="px-4 py-2.5 font-medium">Retention</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-slate-700">
                  {data.segment_comparison.map((row) => (
                    <tr key={row.segment} className="hover:bg-slate-50/70">
                      <td className="px-5 py-3 font-semibold text-slate-900">
                        {formatSegment(row.segment)}
                      </td>
                      <td className="px-4 py-3">{row.active_accounts}</td>
                      <td className="px-4 py-3">{row.churned_accounts}</td>
                      <td className="px-4 py-3 font-medium">{formatCurrency(row.mrr)}</td>
                      <td className="px-4 py-3">{formatCurrency(row.arr)}</td>
                      <td className="px-4 py-3 font-medium text-rose-700">
                        {formatPct(row.logo_churn_pct)}
                      </td>
                      <td className="px-4 py-3 font-medium text-emerald-700">
                        {formatPct(row.customer_retention_pct)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          {/* Feature Adoption & Onboarding Funnel Row */}
          <div className="grid gap-5 lg:grid-cols-2">
            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
              <h2 className="text-sm font-semibold text-slate-900">
                Feature Adoption & Friction Events (FR-028)
              </h2>
              <p className="text-xs text-slate-500">
                Distinct customer accounts observing each tracked event in{" "}
                <code>taskflow_usage_events</code>.
              </p>
              <div className="mt-4 space-y-3">
                {data.feature_adoption.map((item) => {
                  const pct = item.adoption_pct ?? 0;
                  return (
                    <div key={item.event_name} className="space-y-1">
                      <div className="flex items-center justify-between text-xs">
                        <span className="flex items-center gap-1.5 font-medium text-slate-800">
                          {item.is_error_event && (
                            <AlertTriangle className="h-3.5 w-3.5 text-rose-500" />
                          )}
                          {item.display_name}
                        </span>
                        <span className="text-slate-500">
                          <strong>{formatPct(item.adoption_pct)}</strong> ({item.distinct_customers}/
                          {item.eligible_customers} accts · {item.event_count} events)
                        </span>
                      </div>
                      <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100">
                        <div
                          className={`h-full rounded-full ${
                            item.is_error_event ? "bg-rose-500" : "bg-indigo-600"
                          }`}
                          style={{ width: `${Math.min(100, Math.max(2, pct))}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>

            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
              <h2 className="text-sm font-semibold text-slate-900">
                Onboarding & Usage Funnel (FR-029)
              </h2>
              <p className="text-xs text-slate-500">
                Deterministic account progression from provisioning to active reporting adoption.
              </p>
              <div className="mt-4 space-y-3">
                {data.funnel_stages.map((stage) => {
                  const pct = stage.conversion_from_start_pct ?? 0;
                  return (
                    <div key={stage.stage_id} className="space-y-1">
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-medium text-slate-900">{stage.stage_name}</span>
                        <span className="text-slate-600">
                          <strong>{stage.customer_count}</strong> accts ·{" "}
                          {formatPct(stage.conversion_from_start_pct)} overall
                          {stage.step_conversion_pct !== null && (
                            <span className="text-slate-400">
                              {" "}
                              (step: {stage.step_conversion_pct.toFixed(1)}%)
                            </span>
                          )}
                        </span>
                      </div>
                      <div className="h-2.5 w-full overflow-hidden rounded-full bg-slate-100">
                        <div
                          className="h-full rounded-full bg-emerald-600"
                          style={{ width: `${Math.min(100, Math.max(2, pct))}%` }}
                        />
                      </div>
                      <p className="text-[11px] text-slate-400">{stage.description}</p>
                    </div>
                  );
                })}
              </div>
            </section>
          </div>
        </>
      )}

      {/* Governed Metric Dictionary (v1) Collapsible Panel */}
      {data && (
        <section className="rounded-xl border border-slate-200 bg-white shadow-xs">
          <button
            type="button"
            onClick={() => setDictionaryOpen((prev) => !prev)}
            className="flex w-full items-center justify-between px-5 py-3.5 text-left"
          >
            <div className="flex items-center gap-2">
              <BookOpen className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold text-slate-900">
                Governed Metric Dictionary (v1.0) & Methodology Limitations
              </span>
            </div>
            {dictionaryOpen ? (
              <ChevronUp className="h-4 w-4 text-slate-500" />
            ) : (
              <ChevronDown className="h-4 w-4 text-slate-500" />
            )}
          </button>

          {dictionaryOpen && (
            <div className="space-y-4 border-t border-slate-200 px-5 py-4 text-xs">
              <div className="grid gap-3 md:grid-cols-2">
                {data.metric_definitions.map((m) => (
                  <div
                    key={m.metric_id}
                    className="rounded-lg border border-slate-200 bg-slate-50/70 p-3"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">{m.display_name}</span>
                      <span className="rounded bg-indigo-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-700">
                        v{m.version}
                      </span>
                    </div>
                    <p className="mt-1 text-slate-600">{m.business_purpose}</p>
                    <p className="mt-1.5 font-mono text-[11px] text-slate-800">{m.formula}</p>
                    <dl className="mt-2 space-y-0.5 text-[11px] text-slate-500">
                      <div>
                        <dt className="inline font-semibold text-slate-700">Numerator: </dt>
                        <dd className="inline">{m.numerator}</dd>
                      </div>
                      <div>
                        <dt className="inline font-semibold text-slate-700">Denominator: </dt>
                        <dd className="inline">{m.denominator}</dd>
                      </div>
                      <div>
                        <dt className="inline font-semibold text-slate-700">Grain: </dt>
                        <dd className="inline">{m.grain}</dd>
                      </div>
                      <div>
                        <dt className="inline font-semibold text-slate-700">Missing Data: </dt>
                        <dd className="inline">{m.missing_data_behaviour}</dd>
                      </div>
                    </dl>
                  </div>
                ))}
              </div>

              {data.limitations.length > 0 && (
                <div className="flex items-start gap-2 rounded-lg border border-sky-200 bg-sky-50/70 p-3 text-sky-900">
                  <Info className="mt-0.5 h-4 w-4 shrink-0 text-sky-600" />
                  <ul className="space-y-1">
                    {data.limitations.map((lim, idx) => (
                      <li key={`lim-${idx}`}>• {lim}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
