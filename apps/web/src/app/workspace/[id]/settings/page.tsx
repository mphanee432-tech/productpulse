"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Gauge, Loader2, Save, ShieldCheck } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import { fetchWorkspaceBudgetStatus, updateWorkspaceBudgetApi } from "@/lib/api";

function pct(used: number, limit: number): number {
  if (limit <= 0) {
    return 0;
  }
  return Math.min(100, Math.round((used / limit) * 100));
}

export default function WorkspaceSettingsPage() {
  const { session, accessToken } = useAuth();
  const { workspaceId, workspace } = useWorkspace();
  const queryClient = useQueryClient();

  const isSynthetic = workspace?.workspace_type === "synthetic";
  const isAdmin = workspace?.role === "admin";

  const budgetQuery = useQuery({
    queryKey: ["workspace-budgets", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceBudgetStatus(workspaceId, accessToken ?? "", signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const [runLimit, setRunLimit] = useState<string>("200");
  const [tokenLimit, setTokenLimit] = useState<string>("1000000");
  const [costLimit, setCostLimit] = useState<string>("5");
  const [perRunTokens, setPerRunTokens] = useState<string>("50000");
  const [perRunCalls, setPerRunCalls] = useState<string>("16");
  const [savedNotice, setSavedNotice] = useState<boolean>(false);

  useEffect(() => {
    if (budgetQuery.data?.budget) {
      const b = budgetQuery.data.budget;
      setRunLimit(String(b.monthly_run_limit));
      setTokenLimit(String(b.monthly_token_limit));
      setCostLimit(String(b.monthly_cost_limit_usd));
      setPerRunTokens(String(b.per_run_token_limit));
      setPerRunCalls(String(b.per_run_llm_call_limit));
    }
  }, [budgetQuery.data]);

  const updateMutation = useMutation({
    mutationFn: () =>
      updateWorkspaceBudgetApi(
        workspaceId,
        {
          monthly_run_limit: Number(runLimit),
          monthly_token_limit: Number(tokenLimit),
          monthly_cost_limit_usd: Number(costLimit),
          per_run_token_limit: Number(perRunTokens),
          per_run_llm_call_limit: Number(perRunCalls),
        },
        accessToken ?? "",
      ),
    onSuccess: (updated) => {
      queryClient.setQueryData(["workspace-budgets", workspaceId], updated);
      setSavedNotice(true);
      setTimeout(() => setSavedNotice(false), 3000);
    },
  });

  function handleBudgetSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!isAdmin) {
      return;
    }
    updateMutation.mutate();
  }

  const budgetData = budgetQuery.data;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Workspace Settings</h1>
        <p className="text-sm text-slate-500">
          Workspace identity, provenance classification, RBAC session, and AI usage budgets
          (FR-007).
        </p>
      </div>

      {/* Identity & RBAC Card */}
      <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
        <dl className="grid gap-5 sm:grid-cols-2">
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Workspace Name
            </dt>
            <dd className="mt-1 text-sm font-semibold text-slate-900">
              {workspace?.name ?? "Loading..."}
            </dd>
          </div>

          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Workspace ID
            </dt>
            <dd className="mt-1 font-mono text-xs text-slate-700">{workspaceId}</dd>
          </div>

          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Data Provenance Type
            </dt>
            <dd className="mt-1">
              <span
                className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                  isSynthetic
                    ? "bg-amber-100 text-amber-800"
                    : "bg-emerald-100 text-emerald-800"
                }`}
              >
                {isSynthetic ? "Synthetic" : "Real-World"}
              </span>
            </dd>
          </div>

          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Your RBAC Role
            </dt>
            <dd className="mt-1 inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-2.5 py-0.5 font-mono text-xs font-semibold text-indigo-700">
              <ShieldCheck className="h-3.5 w-3.5" />
              {workspace?.role ?? "member"}
            </dd>
          </div>

          <div className="sm:col-span-2">
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Signed-In Account
            </dt>
            <dd className="mt-1 text-sm text-slate-800">
              {session?.user.email ?? session?.user.id ?? "Unknown"}
            </dd>
          </div>
        </dl>
      </div>

      {/* Workspace AI Budgets & Usage (FR-007) */}
      <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Gauge className="h-5 w-5 text-indigo-600" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                Workspace AI Budgets &amp; Usage (FR-007)
              </h2>
              <p className="text-xs text-slate-500">
                Atomic pre-run budget reservation fails closed with HTTP 429 BUDGET_EXCEEDED before
                invoking any LLM.
              </p>
            </div>
          </div>
          {budgetData && (
            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 font-mono text-xs text-slate-600">
              Period: {budgetData.usage.period_month}
            </span>
          )}
        </div>

        {budgetQuery.isLoading ? (
          <div className="mt-4 flex items-center text-xs text-slate-500">
            <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
            Loading workspace AI budget status...
          </div>
        ) : budgetQuery.isError || !budgetData ? (
          <div className="mt-4 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
            Unable to load workspace AI budgets. Ensure migration 0010 has been applied.
          </div>
        ) : (
          <div className="mt-5 space-y-6">
            {/* Progress Bars */}
            <div className="grid gap-4 sm:grid-cols-3">
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-medium text-slate-700">Monthly Runs</span>
                  <span className="font-mono font-semibold text-slate-900">
                    {budgetData.usage.runs_used} / {budgetData.budget.monthly_run_limit}
                  </span>
                </div>
                <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-200">
                  <div
                    className="h-full bg-indigo-600 transition-all"
                    style={{
                      width: `${pct(budgetData.usage.runs_used, budgetData.budget.monthly_run_limit)}%`,
                    }}
                  />
                </div>
                <p className="mt-1.5 text-[11px] text-slate-500">
                  {budgetData.usage.runs_remaining} remaining ({budgetData.usage.runs_reserved}{" "}
                  reserved)
                </p>
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-medium text-slate-700">Monthly Tokens</span>
                  <span className="font-mono font-semibold text-slate-900">
                    {budgetData.usage.tokens_used.toLocaleString()} /{" "}
                    {budgetData.budget.monthly_token_limit.toLocaleString()}
                  </span>
                </div>
                <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-200">
                  <div
                    className="h-full bg-emerald-600 transition-all"
                    style={{
                      width: `${pct(budgetData.usage.tokens_used, budgetData.budget.monthly_token_limit)}%`,
                    }}
                  />
                </div>
                <p className="mt-1.5 text-[11px] text-slate-500">
                  {budgetData.usage.tokens_remaining.toLocaleString()} remaining
                </p>
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-medium text-slate-700">Monthly Spend Cap</span>
                  <span className="font-mono font-semibold text-slate-900">
                    ${budgetData.usage.cost_usd_used.toFixed(2)} / $
                    {budgetData.budget.monthly_cost_limit_usd.toFixed(2)}
                  </span>
                </div>
                <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-200">
                  <div
                    className="h-full bg-amber-500 transition-all"
                    style={{
                      width: `${pct(budgetData.usage.cost_usd_used, budgetData.budget.monthly_cost_limit_usd)}%`,
                    }}
                  />
                </div>
                <p className="mt-1.5 text-[11px] text-slate-500">
                  Per-run cap: {budgetData.budget.per_run_token_limit.toLocaleString()} tok ·{" "}
                  {budgetData.budget.per_run_llm_call_limit} calls
                </p>
              </div>
            </div>

            {/* Admin-Only Configuration Form */}
            {!isAdmin ? (
              <p className="rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-600">
                Read-only view: only workspace <code className="font-semibold">admin</code> users
                can modify AI budget caps.
              </p>
            ) : (
              <form
                onSubmit={handleBudgetSubmit}
                className="space-y-4 border-t border-slate-200 pt-5"
              >
                <div className="grid gap-4 sm:grid-cols-3 lg:grid-cols-5">
                  <div>
                    <label className="block text-xs font-medium text-slate-700">
                      Monthly Run Limit
                    </label>
                    <input
                      type="number"
                      min={1}
                      value={runLimit}
                      onChange={(e) => setRunLimit(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700">
                      Monthly Token Limit
                    </label>
                    <input
                      type="number"
                      min={1000}
                      value={tokenLimit}
                      onChange={(e) => setTokenLimit(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700">
                      Monthly Cost ($ USD)
                    </label>
                    <input
                      type="number"
                      min={0}
                      step="0.5"
                      value={costLimit}
                      onChange={(e) => setCostLimit(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700">
                      Per-Run Token Cap
                    </label>
                    <input
                      type="number"
                      min={1000}
                      value={perRunTokens}
                      onChange={(e) => setPerRunTokens(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700">
                      Per-Run LLM Calls
                    </label>
                    <input
                      type="number"
                      min={1}
                      value={perRunCalls}
                      onChange={(e) => setPerRunCalls(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                </div>

                {updateMutation.isError && (
                  <div className="flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                    <span>
                      {updateMutation.error instanceof Error
                        ? updateMutation.error.message
                        : "Failed to update workspace budgets."}
                    </span>
                  </div>
                )}

                <div className="flex items-center justify-between">
                  {savedNotice ? (
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-700">
                      <CheckCircle2 className="h-4 w-4" />
                      Budgets updated cleanly.
                    </span>
                  ) : (
                    <span />
                  )}
                  <button
                    type="submit"
                    disabled={updateMutation.isPending}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                  >
                    {updateMutation.isPending ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Save className="h-3.5 w-3.5" />
                    )}
                    Save Budget Limits
                  </button>
                </div>
              </form>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
