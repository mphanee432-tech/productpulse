"use client";

import type { Session } from "@supabase/supabase-js";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Database,
  FileText,
  Lightbulb,
  Loader2,
  Lock,
  LogOut,
  MessageSquareText,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  TrendingUp,
} from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { ChurnTrendChart } from "@/components/churn-trend-chart";
import {
  DEMO_WORKSPACE_ID,
  fetchInvestigationEvents,
  fetchWorkspaceMetrics,
  getApiBaseUrl,
  seedDemoWorkspace,
  streamV0Investigation,
  type EvidenceItem,
  type InvestigationRoute,
  type StreamEventFrame,
  type V0InvestigationResponse,
} from "@/lib/api";
import { getSupabaseClient, isSupabaseConfigured } from "@/lib/supabase";

type ActiveTab = "overview" | "investigations";

function formatRouteLabel(route: InvestigationRoute): string {
  if (route === "analytics_only") {
    return "Supervisor -> Analytics Only";
  }
  if (route === "feedback_only") {
    return "Supervisor -> Feedback Only";
  }
  return "Supervisor -> Feedback + Analytics (Parallel)";
}

const SAMPLE_PROMPTS: readonly string[] = [
  "Why has enterprise customer churn increased?",
  "What performance or timeout issues are enterprise accounts reporting?",
  "Are customers experiencing slow CSV or PDF exports?",
];

function formatMetricValue(item: EvidenceItem): string {
  if (item.unit === "percent") {
    return `${item.value.toFixed(2)}%`;
  }
  if (item.unit === "usd") {
    return `$${item.value.toLocaleString("en-US", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })}`;
  }
  return item.value.toLocaleString("en-US");
}

export function DashboardShell() {
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<ActiveTab>("overview");
  const [workspaceId] = useState<string>(DEMO_WORKSPACE_ID);
  const [queryInput, setQueryInput] = useState<string>(SAMPLE_PROMPTS[0]);

  const [session, setSession] = useState<Session | null>(null);
  const [authLoading, setAuthLoading] = useState<boolean>(true);
  const [authError, setAuthError] = useState<string | null>(null);
  const [emailInput, setEmailInput] = useState<string>("");
  const [passwordInput, setPasswordInput] = useState<string>("");
  const [signingIn, setSigningIn] = useState<boolean>(false);

  const supabaseReady = isSupabaseConfigured();
  const accessToken = session?.access_token ?? "";

  useEffect(() => {
    if (!supabaseReady) {
      setAuthLoading(false);
      return;
    }
    const supabase = getSupabaseClient();
    let mounted = true;

    void supabase.auth.getSession().then(({ data, error }) => {
      if (!mounted) {
        return;
      }
      if (error) {
        setAuthError(error.message);
      }
      setSession(data.session ?? null);
      setAuthLoading(false);
    });

    const { data: listener } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      if (!mounted) {
        return;
      }
      setSession(nextSession);
      if (!nextSession) {
        queryClient.clear();
      }
    });

    return () => {
      mounted = false;
      listener.subscription.unsubscribe();
    };
  }, [queryClient, supabaseReady]);

  async function handleSignIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAuthError(null);
    setSigningIn(true);
    try {
      const supabase = getSupabaseClient();
      const { error } = await supabase.auth.signInWithPassword({
        email: emailInput.trim(),
        password: passwordInput,
      });
      if (error) {
        setAuthError(error.message);
      } else {
        setPasswordInput("");
      }
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Sign in failed.");
    } finally {
      setSigningIn(false);
    }
  }

  async function handleSignOut() {
    setAuthError(null);
    try {
      const supabase = getSupabaseClient();
      await supabase.auth.signOut();
    } finally {
      setSession(null);
      queryClient.clear();
    }
  }

  const metricsQuery = useQuery({
    queryKey: ["workspace-metrics", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceMetrics(workspaceId, accessToken, signal),
    enabled: Boolean(accessToken),
  });

  const seedMutation = useMutation({
    mutationFn: () => seedDemoWorkspace(accessToken),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["workspace-metrics", workspaceId] });
    },
  });

  const [timelineEvents, setTimelineEvents] = useState<StreamEventFrame[]>([]);
  const [activeInvestigationId, setActiveInvestigationId] = useState<string | null>(null);
  const [lastSequence, setLastSequence] = useState<number>(0);
  const [streamResult, setStreamResult] = useState<V0InvestigationResponse | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [isReplaying, setIsReplaying] = useState<boolean>(false);

  async function handleStartStream(question: string) {
    setIsStreaming(true);
    setStreamError(null);
    setStreamResult(null);
    setTimelineEvents([]);
    setActiveInvestigationId(null);
    setLastSequence(0);

    try {
      const result = await streamV0Investigation(
        workspaceId,
        accessToken,
        question,
        (frame) => {
          setTimelineEvents((prev) => [...prev, frame]);
          setLastSequence((prev) => Math.max(prev, frame.sequence));
          const invId = frame.payload.investigation_id;
          if (typeof invId === "string" && invId.length > 0) {
            setActiveInvestigationId(invId);
          }
        },
        6,
        "multi_agent",
      );
      if (result) {
        setStreamResult(result);
      }
    } catch (err) {
      setStreamError(err instanceof Error ? err.message : "Investigation stream interrupted.");
    } finally {
      setIsStreaming(false);
    }
  }

  async function handleReplayEvents() {
    if (!activeInvestigationId || !accessToken) {
      return;
    }
    setIsReplaying(true);
    setStreamError(null);
    try {
      const snapshot = await fetchInvestigationEvents(
        workspaceId,
        activeInvestigationId,
        lastSequence,
        accessToken,
      );
      if (snapshot.events.length > 0) {
        const mapped: StreamEventFrame[] = snapshot.events.map((ev) => ({
          sequence: ev.sequence,
          eventType: ev.event_type,
          payload: ev.event_payload,
        }));
        setTimelineEvents((prev) => [...prev, ...mapped]);
        const maxSeq = Math.max(...snapshot.events.map((ev) => ev.sequence));
        setLastSequence((prev) => Math.max(prev, maxSeq));
      }
      if (snapshot.result_payload) {
        setStreamResult(snapshot.result_payload);
      }
    } catch (err) {
      setStreamError(err instanceof Error ? err.message : "Event replay failed.");
    } finally {
      setIsReplaying(false);
    }
  }

  function handleInvestigationSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = queryInput.trim();
    if (trimmed.length < 3 || !accessToken || isStreaming) {
      return;
    }
    setActiveTab("investigations");
    void handleStartStream(trimmed);
  }

  if (authLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
        Checking Supabase session...
      </div>
    );
  }

  if (!session) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
        <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 text-white">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-lg font-semibold text-slate-900">ProductPulse AI</h1>
              <p className="text-xs text-slate-500">V0 TaskFlow · Supabase Auth Sign In</p>
            </div>
          </div>

          {!supabaseReady && (
            <div className="mt-5 rounded-lg border border-amber-200 bg-amber-50 p-3.5 text-xs text-amber-900">
              Configure <code className="font-mono">NEXT_PUBLIC_SUPABASE_URL</code> and{" "}
              <code className="font-mono">NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY</code> in{" "}
              <code className="font-mono">apps/web/.env.local</code> to sign in.
            </div>
          )}

          {authError && (
            <div className="mt-5 flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span>{authError}</span>
            </div>
          )}

          <form onSubmit={handleSignIn} className="mt-6 space-y-4">
            <div>
              <label htmlFor="auth-email" className="block text-xs font-semibold text-slate-700">
                Email
              </label>
              <input
                id="auth-email"
                type="email"
                required
                autoComplete="email"
                value={emailInput}
                onChange={(e) => setEmailInput(e.target.value)}
                placeholder="you@example.com"
                className="mt-1.5 w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-200 focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="auth-password" className="block text-xs font-semibold text-slate-700">
                Password
              </label>
              <input
                id="auth-password"
                type="password"
                required
                autoComplete="current-password"
                value={passwordInput}
                onChange={(e) => setPasswordInput(e.target.value)}
                placeholder="Enter your Supabase Auth password"
                className="mt-1.5 w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-200 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={!supabaseReady || signingIn}
              className="flex w-full items-center justify-center gap-2 rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {signingIn ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Lock className="h-4 w-4" />
              )}
              {signingIn ? "Signing in..." : "Sign In"}
            </button>
          </form>

          <p className="mt-5 text-center text-[11px] text-slate-400">
            Protected by POC-05 Supabase JWT + PostgreSQL Row Level Security.
          </p>
        </div>
      </div>
    );
  }

  const metrics = metricsQuery.data;
  const hasSeededData = (metrics?.kpis.total_support_tickets ?? 0) > 0;
  const churnDelta =
    metrics !== undefined
      ? metrics.kpis.enterprise_churn_nov_pct - metrics.kpis.enterprise_churn_oct_pct
      : null;

  return (
    <div className="flex min-h-screen bg-slate-50 text-slate-900">
      {/* Left Navigation Sidebar */}
      <aside className="hidden w-64 shrink-0 flex-col border-r border-slate-200 bg-white lg:flex">
        <div className="flex items-center gap-2.5 border-b border-slate-200 px-5 py-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600 text-white">
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <p className="text-sm font-semibold tracking-tight text-slate-900">ProductPulse AI</p>
            <p className="text-xs text-slate-500">V0 Technical Validation</p>
          </div>
        </div>

        <nav className="flex-1 space-y-1 p-3" aria-label="Workspace navigation">
          <button
            type="button"
            onClick={() => setActiveTab("overview")}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              activeTab === "overview"
                ? "bg-indigo-50 text-indigo-700"
                : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <BarChart3 className="h-4 w-4" />
              Overview
            </span>
            <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
              V0
            </span>
          </button>

          <button
            type="button"
            onClick={() => setActiveTab("investigations")}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              activeTab === "investigations"
                ? "bg-indigo-50 text-indigo-700"
                : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Search className="h-4 w-4" />
              AI Investigations
            </span>
            <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
              V0
            </span>
          </button>

          <div className="pt-4">
            <p className="px-3 pb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Roadmap Modules
            </p>
            {[
              { label: "Feedback Hub", icon: MessageSquareText },
              { label: "Opportunities", icon: Lightbulb },
              { label: "Product Artifacts", icon: FileText },
              { label: "AI Governance", icon: ShieldCheck },
            ].map(({ label, icon: Icon }) => (
              <div
                key={label}
                aria-disabled="true"
                className="flex items-center justify-between rounded-lg px-3 py-2 text-sm text-slate-400"
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="h-4 w-4" />
                  {label}
                </span>
                <span className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] font-medium text-slate-500">
                  Planned
                </span>
              </div>
            ))}
          </div>
        </nav>

        <div className="border-t border-slate-200 p-4 text-xs text-slate-500">
          <p className="font-medium text-slate-700">POC Stack Active</p>
          <p className="mt-1">POC-05 RLS · POC-06 SQL · POC-07 Hybrid RAG</p>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top Banner */}
        <header className="border-b border-slate-200 bg-white px-6 py-4">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4">
            <div className="flex flex-wrap items-center gap-3">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-xs font-semibold text-amber-800">
                <Database className="h-3.5 w-3.5" />
                TaskFlow · Synthetic SaaS Workspace
              </span>
              <span className="rounded-md bg-slate-100 px-2 py-1 font-mono text-xs text-slate-600">
                ws: {workspaceId.slice(0, 8)}...
              </span>
              <div className="flex gap-1 lg:hidden">
                <button
                  type="button"
                  onClick={() => setActiveTab("overview")}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                    activeTab === "overview"
                      ? "bg-indigo-600 text-white"
                      : "bg-slate-100 text-slate-700"
                  }`}
                >
                  Overview
                </button>
                <button
                  type="button"
                  onClick={() => setActiveTab("investigations")}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                    activeTab === "investigations"
                      ? "bg-indigo-600 text-white"
                      : "bg-slate-100 text-slate-700"
                  }`}
                >
                  Investigations
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <span className="hidden text-xs font-medium text-slate-600 sm:inline">
                {session.user.email ?? session.user.id.slice(0, 8)}
              </span>
              <button
                type="button"
                onClick={() => seedMutation.mutate()}
                disabled={seedMutation.isPending}
                className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-60"
              >
                {seedMutation.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="h-3.5 w-3.5" />
                )}
                {seedMutation.isPending ? "Seeding / Verifying..." : "Seed / Verify Demo Data"}
              </button>
              <button
                type="button"
                onClick={() => void handleSignOut()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 transition hover:bg-slate-100"
              >
                <LogOut className="h-3.5 w-3.5" />
                Sign Out
              </button>
            </div>
          </div>

          {seedMutation.isSuccess && (
            <div className="mx-auto mt-3 flex max-w-6xl items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2 text-xs text-emerald-800">
              <CheckCircle2 className="h-4 w-4 shrink-0" />
              <span>
                {seedMutation.data.already_seeded
                  ? "Demo workspace verified (already seeded — zero Gemini embedding quota consumed)."
                  : "Demo workspace seeded cleanly with TaskFlow Scenario S01 + 1536d embeddings."}{" "}
                Customers: {seedMutation.data.summary.customers_count}, Tickets:{" "}
                {seedMutation.data.summary.support_tickets_count} (Embedded:{" "}
                {seedMutation.data.summary.embedded_tickets_count}).
              </span>
            </div>
          )}

          {seedMutation.isError && (
            <div className="mx-auto mt-3 flex max-w-6xl items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-rose-800">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span>Seed failed: {seedMutation.error.message}</span>
            </div>
          )}
        </header>

        <main className="mx-auto w-full max-w-6xl flex-1 space-y-8 px-6 py-6">
          {/* OVERVIEW SECTION */}
          <section
            aria-labelledby="overview-heading"
            className={activeTab === "overview" ? "space-y-6" : "space-y-6"}
          >
            <div className="flex flex-wrap items-end justify-between gap-2">
              <div>
                <h1 id="overview-heading" className="text-xl font-semibold text-slate-900">
                  Product Overview
                </h1>
                <p className="text-sm text-slate-500">
                  Governed read-only SQL metrics under PostgreSQL Row Level Security (POC-06).
                </p>
              </div>
              {metrics && (
                <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-medium text-slate-600">
                  dataset: {metrics.dataset_version} · provenance: {metrics.provenance}
                </span>
              )}
            </div>

            {metricsQuery.isLoading && (
              <div className="flex items-center gap-2.5 rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-600">
                <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
                Loading governed workspace metrics from FastAPI...
              </div>
            )}

            {metricsQuery.isError && (
              <div className="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-800">
                <p className="font-semibold">Unable to load workspace metrics</p>
                <p className="mt-1 text-xs">{metricsQuery.error.message}</p>
                <p className="mt-2 text-xs text-rose-700">
                  Check that the configured FastAPI endpoint is reachable at{" "}
                  <code className="rounded bg-rose-100 px-1 py-0.5">{getApiBaseUrl()}</code>{" "}
                  then retry &ldquo;Seed / Verify Demo Data&rdquo;.
                </p>
              </div>
            )}

            {metrics && !hasSeededData && (
              <div className="rounded-xl border border-amber-200 bg-amber-50 p-5 text-sm text-amber-900">
                <p className="font-semibold">Demo workspace is currently empty</p>
                <p className="mt-1 text-xs">
                  Click <strong>Seed / Verify Demo Data</strong> in the top bar to populate the
                  deterministic TaskFlow Scenario S01 dataset and 1536-dim embeddings.
                </p>
              </div>
            )}

            {metrics && hasSeededData && (
              <>
                {/* 3 KPI Cards */}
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
                      Overall active MRR: $
                      {metrics.kpis.overall_mrr_nov_usd.toLocaleString("en-US")}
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
                      Out of {metrics.kpis.total_support_tickets} total TaskFlow support tickets
                    </p>
                    <p className="mt-3 text-[11px] font-medium text-slate-400">
                      provenance: {metrics.provenance}
                    </p>
                  </div>
                </div>

                {/* Recharts Monthly Churn Trend */}
                <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
                  <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h2 className="text-sm font-semibold text-slate-900">
                        Monthly Logo Churn Trend (2026-08 to 2026-11)
                      </h2>
                      <p className="text-xs text-slate-500">
                        Enterprise segment vs overall workspace churn rate (Scenario S01).
                      </p>
                    </div>
                    <span className="rounded bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                      Synthetic Data
                    </span>
                  </div>
                  <ChurnTrendChart data={metrics.churn_trend} />
                </div>
              </>
            )}
          </section>

          {/* AI INVESTIGATION (V0) SECTION */}
          <section
            aria-labelledby="investigation-heading"
            className="space-y-5 rounded-xl border border-slate-200 bg-white p-6 shadow-xs"
          >
            <div>
              <h2 id="investigation-heading" className="text-lg font-semibold text-slate-900">
                AI Investigation (POC-03 Multi-Agent Synthesis)
              </h2>
              <p className="text-sm text-slate-500">
                LangGraph Supervisor routes dynamically to parallel Analytics (POC-06) and Feedback
                Hybrid RAG (POC-07) specialists, persisted with PostgreSQL checkpointing.
              </p>
            </div>

            <form onSubmit={handleInvestigationSubmit} className="space-y-3">
              <div className="flex flex-col gap-2 sm:flex-row">
                <label htmlFor="v0-query-input" className="sr-only">
                  Investigation question
                </label>
                <input
                  id="v0-query-input"
                  type="text"
                  value={queryInput}
                  onChange={(e) => setQueryInput(e.target.value)}
                  placeholder="Ask a question about TaskFlow churn or customer feedback..."
                  className="flex-1 rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-200 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={isStreaming || queryInput.trim().length < 3}
                  className="inline-flex items-center justify-center gap-2 rounded-lg bg-slate-900 px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {isStreaming ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Search className="h-4 w-4" />
                  )}
                  {isStreaming ? "Streaming Progress..." : "Run Investigation"}
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-medium text-slate-500">Sample prompts:</span>
                {SAMPLE_PROMPTS.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => setQueryInput(prompt)}
                    className="rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-700 transition hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-700"
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </form>

            {/* Live SSE Execution Timeline */}
            {timelineEvents.length > 0 && (
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                    Live Execution Timeline (SSE)
                  </p>
                  {activeInvestigationId && (
                    <span className="font-mono text-[11px] text-slate-500">
                      run: {activeInvestigationId.slice(0, 8)}... · seq #{lastSequence}
                    </span>
                  )}
                </div>
                <ol className="mt-2.5 flex flex-wrap items-center gap-2">
                  {timelineEvents.map((ev) => {
                    const agentLabel =
                      typeof ev.payload.agent === "string" ? ev.payload.agent : ev.eventType;
                    return (
                      <li
                        key={`${ev.sequence}-${ev.eventType}`}
                        className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700"
                      >
                        <CheckCircle2 className="h-3 w-3 text-emerald-600" />
                        <span className="font-mono">#{ev.sequence}</span>
                        <span>{agentLabel}</span>
                      </li>
                    );
                  })}
                  {isStreaming && (
                    <li className="inline-flex items-center gap-1.5 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-[11px] font-medium text-indigo-700">
                      <Loader2 className="h-3 w-3 animate-spin" />
                      Running...
                    </li>
                  )}
                </ol>
              </div>
            )}

            {streamError && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
                <div>
                  <p className="font-semibold">Investigation stream interrupted</p>
                  <p className="mt-1 text-xs">{streamError}</p>
                </div>
                {activeInvestigationId && (
                  <button
                    type="button"
                    onClick={() => void handleReplayEvents()}
                    disabled={isReplaying}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-rose-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-rose-800 disabled:opacity-60"
                  >
                    {isReplaying ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3.5 w-3.5" />
                    )}
                    Reconnect / Replay Events
                  </button>
                )}
              </div>
            )}

            {!isStreaming && !streamResult && !streamError && (
              <div className="rounded-lg border border-dashed border-slate-200 bg-slate-50 p-5 text-center text-sm text-slate-500">
                Submit a question above to stream live multi-agent progress and inspect grounded
                SQL metrics + Hybrid RAG support ticket citations.
              </div>
            )}

            {streamResult && (
              <div className="space-y-6 pt-2">
                {/* Multi-Agent Synthesis Card */}
                <div className="space-y-4 rounded-xl border border-indigo-200 bg-indigo-50/40 p-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-indigo-600 px-3 py-1 text-xs font-semibold text-white">
                        <Sparkles className="h-3.5 w-3.5" />
                        {formatRouteLabel(streamResult.route)}
                      </span>
                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-semibold ${
                          streamResult.validation_passed
                            ? "bg-emerald-100 text-emerald-800"
                            : "bg-amber-100 text-amber-800"
                        }`}
                      >
                        <ShieldCheck className="h-3.5 w-3.5" />
                        {streamResult.validation_passed
                          ? "Validated"
                          : "Validated with warnings"}
                      </span>
                    </div>
                    <span className="font-mono text-[11px] text-slate-500">
                      thread: {streamResult.thread_id}
                    </span>
                  </div>

                  {/* Execution Trace Strip */}
                  {streamResult.execution_trace && (
                    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-[11px] text-slate-600">
                      <span>mode: {streamResult.execution_trace.execution_mode ?? "multi_agent"}</span>
                      <span>·</span>
                      <span>exit: {streamResult.execution_trace.loop_exit_reason ?? "passed"}</span>
                      <span>·</span>
                      <span>llm_calls: {streamResult.execution_trace.llm_calls.count}</span>
                      <span>·</span>
                      <span>retries: {streamResult.execution_trace.synthesis_retries ?? 0}</span>
                      <span>·</span>
                      <span>latency: {streamResult.execution_trace.total_latency_ms.toFixed(0)}ms</span>
                      {streamResult.execution_trace.frozen_nodes_reused &&
                        streamResult.execution_trace.frozen_nodes_reused.length > 0 && (
                          <>
                            <span>·</span>
                            <span>
                              reused: {streamResult.execution_trace.frozen_nodes_reused.join(",")}
                            </span>
                          </>
                        )}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                      Agents Executed:
                    </span>
                    {streamResult.agents_executed.map((agentName, idx) => (
                      <span
                        key={`${agentName}-${idx}`}
                        className="rounded border border-indigo-200 bg-white px-2 py-0.5 font-mono text-[11px] text-indigo-800"
                      >
                        {agentName}
                      </span>
                    ))}
                  </div>

                  <div>
                    <h3 className="text-sm font-semibold text-slate-900">Executive Summary</h3>
                    <p className="mt-1 text-sm leading-relaxed text-slate-700">
                      {streamResult.synthesis.executive_summary}
                    </p>
                  </div>

                  <div className="grid gap-4 md:grid-cols-3">
                    <div className="rounded-lg border border-slate-200 bg-white p-3.5">
                      <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                        Key Findings
                      </h4>
                      <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs text-slate-700">
                        {streamResult.synthesis.key_findings.map((finding) => (
                          <li key={finding}>{finding}</li>
                        ))}
                      </ul>
                    </div>

                    <div className="rounded-lg border border-slate-200 bg-white p-3.5">
                      <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                        Hypotheses (Non-Causal)
                      </h4>
                      <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs text-slate-700">
                        {streamResult.synthesis.hypotheses.map((hyp) => (
                          <li key={hyp}>{hyp}</li>
                        ))}
                      </ul>
                    </div>

                    <div className="rounded-lg border border-slate-200 bg-white p-3.5">
                      <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                        Recommended Actions
                      </h4>
                      <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs text-slate-700">
                        {streamResult.synthesis.recommended_actions.map((action) => (
                          <li key={action}>{action}</li>
                        ))}
                      </ul>
                    </div>
                  </div>

                  {streamResult.synthesis.cited_evidence_ids.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      <span className="text-[11px] font-semibold text-slate-500">
                        Cited Evidence IDs:
                      </span>
                      {streamResult.synthesis.cited_evidence_ids.map((evId) => (
                        <span
                          key={evId}
                          className="rounded bg-slate-200/80 px-2 py-0.5 font-mono text-[11px] text-slate-700"
                        >
                          {evId}
                        </span>
                      ))}
                    </div>
                  )}

                  {streamResult.validation_warnings.length > 0 && (
                    <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">
                      <p className="font-semibold">Validation Warnings</p>
                      <ul className="mt-1 list-disc space-y-1 pl-4">
                        {streamResult.validation_warnings.map((warning) => (
                          <li key={warning}>{warning}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>

                {/* Quantitative SQL Evidence */}
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-semibold text-slate-900">
                      Quantitative Evidence (POC-06 Governed SQL)
                    </h3>
                    <span className="text-xs text-slate-500">
                      provenance: {streamResult.provenance}
                    </span>
                  </div>
                  <div className="overflow-x-auto rounded-lg border border-slate-200">
                    <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                      <thead className="bg-slate-50 text-slate-600">
                        <tr>
                          <th className="px-3.5 py-2.5 font-semibold">Metric</th>
                          <th className="px-3.5 py-2.5 font-semibold">Value</th>
                          <th className="px-3.5 py-2.5 font-semibold">Period</th>
                          <th className="px-3.5 py-2.5 font-semibold">Segment</th>
                          <th className="px-3.5 py-2.5 font-semibold">Source Ref</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 bg-white">
                        {streamResult.metrics_evidence.map((item) => (
                          <tr key={item.evidence_id}>
                            <td className="px-3.5 py-2.5 font-medium text-slate-900">
                              {item.metric}
                            </td>
                            <td className="px-3.5 py-2.5 font-semibold text-indigo-700">
                              {formatMetricValue(item)}
                            </td>
                            <td className="px-3.5 py-2.5 text-slate-600">{item.period ?? "—"}</td>
                            <td className="px-3.5 py-2.5 text-slate-600">
                              {item.segment ?? "all"}
                            </td>
                            <td className="px-3.5 py-2.5 font-mono text-[11px] text-slate-500">
                              {item.source_ref}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                {/* Qualitative Hybrid RAG Evidence */}
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-semibold text-slate-900">
                      Qualitative Customer Feedback Evidence (POC-07 Hybrid RAG)
                    </h3>
                    <span className="text-xs text-slate-500">
                      {streamResult.feedback_evidence.length} citations returned
                    </span>
                  </div>

                  {streamResult.feedback_evidence.length === 0 ? (
                    <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 text-xs text-slate-600">
                      No matching support tickets retrieved for this workspace. Ensure demo data is
                      seeded before running Hybrid RAG queries.
                    </div>
                  ) : (
                    <div className="grid gap-3 md:grid-cols-2">
                      {streamResult.feedback_evidence.map((hit) => (
                        <article
                          key={hit.ticket_id}
                          className="flex flex-col justify-between rounded-lg border border-slate-200 bg-slate-50/70 p-4"
                        >
                          <div>
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="rounded bg-indigo-100 px-2 py-0.5 text-[11px] font-semibold text-indigo-800">
                                {hit.category}
                              </span>
                              <span className="rounded bg-slate-200 px-2 py-0.5 text-[11px] font-medium text-slate-700">
                                {hit.segment}
                              </span>
                              <span className="ml-auto font-mono text-[11px] text-slate-500">
                                RRF {hit.rrf_score.toFixed(4)}
                              </span>
                            </div>
                            <h4 className="mt-2 text-sm font-semibold text-slate-900">
                              {hit.subject}
                            </h4>
                            <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
                              {hit.excerpt}
                            </p>
                          </div>
                          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-2 text-[11px] text-slate-500">
                            <span className="font-mono">{hit.source_ref}</span>
                            <span>provenance: {hit.provenance}</span>
                          </div>
                        </article>
                      ))}
                    </div>
                  )}
                </div>

                {/* Explicit Limitations Notice */}
                <div className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900">
                  <p className="flex items-center gap-1.5 font-semibold">
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                    Limitations &amp; Evidence Grounding Notice
                  </p>
                  <ul className="mt-1.5 list-disc space-y-1 pl-5">
                    {streamResult.limitations.map((limitation) => (
                      <li key={limitation}>{limitation}</li>
                    ))}
                  </ul>
                </div>
              </div>
            )}
          </section>
        </main>
      </div>
    </div>
  );
}
