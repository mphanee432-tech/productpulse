"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  Layers,
  Lightbulb,
  Loader2,
  Lock,
  Sparkles,
  XCircle,
} from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import { OpportunityOstPanel } from "@/components/opportunity-ost-panel";
import { useWorkspace } from "@/components/workspace-shell";
import {
  decideOpportunityApi,
  discoverWorkspaceOpportunitiesApi,
  fetchOpportunityDetail,
  fetchWorkspaceOpportunities,
  type OpportunityDecisionChoice,
  type OpportunityStatus,
} from "@/lib/api";

function statusBadge(status: OpportunityStatus) {
  if (status === "approved") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">
        <CheckCircle2 className="h-3 w-3" /> Approved
      </span>
    );
  }
  if (status === "deferred") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-700">
        <Clock className="h-3 w-3" /> Deferred
      </span>
    );
  }
  if (status === "rejected") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-[11px] font-semibold text-rose-700">
        <XCircle className="h-3 w-3" /> Rejected
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-semibold text-indigo-700">
      <Lightbulb className="h-3 w-3" /> Proposed
    </span>
  );
}

export default function WorkspaceOpportunitiesPage() {
  const { accessToken } = useAuth();
  const { workspace, workspaceId } = useWorkspace();
  const queryClient = useQueryClient();

  const [statusFilter, setStatusFilter] = useState<OpportunityStatus | "">("");
  const [focusQuery, setFocusQuery] = useState<string>("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [decisionRationale, setDecisionRationale] = useState<string>("");

  const role = workspace?.role ?? "viewer";
  const canMutate = role === "admin" || role === "pm";

  const listQuery = useQuery({
    queryKey: ["opportunities", workspaceId, statusFilter],
    queryFn: ({ signal }) =>
      fetchWorkspaceOpportunities(workspaceId, statusFilter, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const detailQuery = useQuery({
    queryKey: ["opportunity-detail", workspaceId, selectedId],
    queryFn: ({ signal }) => fetchOpportunityDetail(workspaceId, selectedId!, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId && selectedId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const discoverMutation = useMutation({
    mutationFn: () => discoverWorkspaceOpportunitiesApi(workspaceId, accessToken, focusQuery),
    onSuccess: (res) => {
      setFocusQuery("");
      if (res.opportunities.length > 0) {
        setSelectedId(res.opportunities[0].id);
      }
      void queryClient.invalidateQueries({ queryKey: ["opportunities", workspaceId] });
    },
  });

  const decisionMutation = useMutation({
    mutationFn: (choice: OpportunityDecisionChoice) =>
      decideOpportunityApi(workspaceId, selectedId!, choice, decisionRationale, accessToken),
    onSuccess: () => {
      setDecisionRationale("");
      void queryClient.invalidateQueries({ queryKey: ["opportunities", workspaceId] });
      void queryClient.invalidateQueries({
        queryKey: ["opportunity-detail", workspaceId, selectedId],
      });
    },
  });

  function handleDiscover(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!canMutate || discoverMutation.isPending) return;
    discoverMutation.mutate();
  }

  const items = listQuery.data?.items ?? [];
  const detail = detailQuery.data ?? null;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Opportunity Hub</h1>
          <p className="text-sm text-slate-500">
            Evidence-backed product opportunities and PM decision governance for{" "}
            <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
          </p>
        </div>
        <Link
          href={`/workspace/${workspaceId}/roadmap`}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
        >
          <Layers className="h-3.5 w-3.5 text-indigo-600" />
          Open RICE Roadmap →
        </Link>
      </div>

      {/* Discovery Bar */}
      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
        {!canMutate ? (
          <div className="flex items-center gap-2 text-xs text-slate-600">
            <Lock className="h-4 w-4 shrink-0 text-slate-400" />
            <span>
              Read-only view (<strong>{role}</strong>). Discovering opportunities and recording PM
              decisions require <strong>Admin</strong> or <strong>PM</strong> role.
            </span>
          </div>
        ) : (
          <form onSubmit={handleDiscover} className="flex flex-col gap-3 sm:flex-row">
            <input
              type="text"
              value={focusQuery}
              onChange={(e) => setFocusQuery(e.target.value)}
              placeholder="Optional focus (e.g., enterprise churn, CSV export timeouts, onboarding)..."
              className="flex-1 rounded-lg border border-slate-300 px-3.5 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={discoverMutation.isPending}
              className="inline-flex items-center justify-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-indigo-700 disabled:opacity-60"
            >
              {discoverMutation.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              {discoverMutation.isPending ? "Discovering..." : "Discover Opportunities"}
            </button>
          </form>
        )}

        {discoverMutation.isError && (
          <div className="mt-3 flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>
              {discoverMutation.error instanceof Error
                ? discoverMutation.error.message
                : "Opportunity discovery failed."}
            </span>
          </div>
        )}
      </section>

      {/* Status Filter Pills */}
      <div className="flex flex-wrap items-center gap-2">
        {(["", "proposed", "approved", "deferred", "rejected"] as const).map((st) => (
          <button
            key={st || "all"}
            type="button"
            onClick={() => setStatusFilter(st)}
            className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
              statusFilter === st
                ? "border-indigo-600 bg-indigo-600 text-white"
                : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
            }`}
          >
            {st ? st[0].toUpperCase() + st.slice(1) : "All"}
          </button>
        ))}
      </div>

      {/* Empty State */}
      {listQuery.isLoading ? (
        <div className="flex items-center gap-2 rounded-xl border border-slate-200 bg-white p-6 text-xs text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-600" /> Loading opportunities...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <Lightbulb className="mx-auto h-8 w-8 text-slate-400" />
          <p className="mt-3 text-sm font-semibold text-slate-900">
            No opportunities discovered yet
          </p>
          <p className="mt-1 text-xs text-slate-500">
            Click <strong>Discover Opportunities</strong> above to synthesize grounded
            opportunities from your workspace evidence, or ingest customer data first.
          </p>
          <div className="mt-4 flex justify-center gap-3">
            <Link
              href={`/workspace/${workspaceId}/sources`}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              <Database className="h-3.5 w-3.5" />
              Open Data Sources
            </Link>
          </div>
        </div>
      ) : (
        <div className="grid gap-5 lg:grid-cols-12">
          {/* Opportunity Cards List */}
          <div className="space-y-3 lg:col-span-5">
            {items.map((opp) => {
              const isSelected = selectedId === opp.id;
              const score = opp.latest_score?.rice_score ?? null;
              return (
                <button
                  key={opp.id}
                  type="button"
                  onClick={() => setSelectedId(opp.id)}
                  className={`block w-full rounded-xl border p-4 text-left transition ${
                    isSelected
                      ? "border-indigo-500 bg-indigo-50/40 shadow-xs"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <h2 className="text-sm font-semibold text-slate-900">{opp.title}</h2>
                    {score !== null ? (
                      <span className="shrink-0 rounded-md bg-slate-900 px-2 py-0.5 font-mono text-xs font-bold text-white">
                        RICE {score.toFixed(1)}
                      </span>
                    ) : (
                      <span className="shrink-0 rounded-md border border-dashed border-amber-300 bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                        Needs Estimate
                      </span>
                    )}
                  </div>
                  <p className="mt-1.5 line-clamp-2 text-xs text-slate-600">
                    {opp.problem_statement}
                  </p>
                  <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                    {statusBadge(opp.status)}
                    <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                      {opp.provenance}
                    </span>
                    {opp.affected_segments.map((seg) => (
                      <span
                        key={seg}
                        className="rounded-full bg-sky-50 px-2 py-0.5 text-[10px] font-medium text-sky-700"
                      >
                        {seg}
                      </span>
                    ))}
                  </div>
                </button>
              );
            })}
          </div>

          {/* Detail & Decision Panel */}
          <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs lg:col-span-7">
            {!selectedId ? (
              <div className="py-16 text-center text-xs text-slate-500">
                Select an opportunity on the left to inspect evidence, facts vs. assumptions, and
                record a PM decision.
              </div>
            ) : detailQuery.isLoading ? (
              <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-500">
                <Loader2 className="h-4 w-4 animate-spin text-indigo-600" /> Loading detail...
              </div>
            ) : !detail ? (
              <p className="py-10 text-center text-xs text-rose-600">
                Unable to load opportunity detail.
              </p>
            ) : (
              <div className="space-y-4 text-xs">
                <div className="flex flex-wrap items-start justify-between gap-2 border-b border-slate-100 pb-3">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900">{detail.title}</h2>
                    <div className="mt-1.5 flex flex-wrap items-center gap-2">
                      {statusBadge(detail.status)}
                      {detail.latest_score?.rice_score !== null &&
                      detail.latest_score?.rice_score !== undefined ? (
                        <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] font-bold text-white">
                          RICE {detail.latest_score.rice_score.toFixed(2)}
                        </span>
                      ) : (
                        <span className="rounded border border-dashed border-amber-300 bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
                          Needs Estimate
                        </span>
                      )}
                    </div>
                  </div>
                  <Link
                    href={`/workspace/${workspaceId}/roadmap`}
                    className="rounded-lg border border-slate-200 px-2.5 py-1 font-medium text-indigo-600 hover:bg-indigo-50"
                  >
                    Edit RICE on Roadmap
                  </Link>
                </div>

                <div>
                  <h3 className="font-semibold uppercase tracking-wide text-slate-500">
                    Problem Statement
                  </h3>
                  <p className="mt-1 leading-relaxed text-slate-700">{detail.problem_statement}</p>
                </div>

                {/* V3-S4: Solution Hypotheses & Opportunity Solution Tree */}
                <OpportunityOstPanel
                  workspaceId={workspaceId}
                  opportunity={detail}
                  accessToken={accessToken ?? ""}
                  canMutate={canMutate}
                />

                <div className="grid gap-3 md:grid-cols-2">
                  <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                    <h3 className="font-semibold text-slate-800">Observed Facts</h3>
                    <ul className="mt-1.5 space-y-1 text-slate-700">
                      {detail.observed_facts.map((f, i) => (
                        <li key={`f-${i}`}>• {f}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="rounded-lg border border-amber-200 bg-amber-50/40 p-3">
                    <h3 className="font-semibold text-amber-900">Assumptions & Hypotheses</h3>
                    <ul className="mt-1.5 space-y-1 text-amber-900/90">
                      {detail.assumptions_and_hypotheses.map((a, i) => (
                        <li key={`a-${i}`}>• {a}</li>
                      ))}
                    </ul>
                  </div>
                </div>

                <div className="grid gap-3 md:grid-cols-2">
                  <div className="rounded-lg border border-emerald-200 bg-emerald-50/40 p-3">
                    <h3 className="font-semibold text-emerald-900">
                      Supporting Evidence ({detail.supporting_evidence.length})
                    </h3>
                    <ul className="mt-1.5 space-y-1 font-mono text-[11px] text-emerald-800">
                      {detail.supporting_evidence.map((ref) => (
                        <li key={ref}>• {ref}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <h3 className="font-semibold text-slate-800">Contradictory Evidence</h3>
                    <ul className="mt-1.5 space-y-1 text-slate-600">
                      {detail.contradictory_evidence.map((c, i) => (
                        <li key={`c-${i}`}>• {c}</li>
                      ))}
                    </ul>
                  </div>
                </div>

                <div className="rounded-lg border border-sky-200 bg-sky-50/60 p-3 text-sky-900">
                  <p className="font-semibold">Confidence Rationale</p>
                  <p className="mt-1">{detail.confidence_rationale}</p>
                </div>

                {/* PM Decision Controls */}
                {canMutate && (
                  <div className="space-y-2.5 rounded-lg border border-slate-200 bg-slate-50 p-3.5">
                    <p className="font-semibold text-slate-900">
                      Record PM Decision (North Star Audit Log)
                    </p>
                    <textarea
                      rows={2}
                      value={decisionRationale}
                      onChange={(e) => setDecisionRationale(e.target.value)}
                      placeholder="Decision rationale (e.g., aligns with Q4 enterprise retention goal)..."
                      className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none"
                    />
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        disabled={decisionMutation.isPending}
                        onClick={() => decisionMutation.mutate("approved")}
                        className="rounded-lg bg-emerald-600 px-3 py-1.5 font-semibold text-white hover:bg-emerald-700 disabled:opacity-60"
                      >
                        Approve
                      </button>
                      <button
                        type="button"
                        disabled={decisionMutation.isPending}
                        onClick={() => decisionMutation.mutate("deferred")}
                        className="rounded-lg bg-amber-500 px-3 py-1.5 font-semibold text-white hover:bg-amber-600 disabled:opacity-60"
                      >
                        Defer
                      </button>
                      <button
                        type="button"
                        disabled={decisionMutation.isPending}
                        onClick={() => decisionMutation.mutate("rejected")}
                        className="rounded-lg bg-rose-600 px-3 py-1.5 font-semibold text-white hover:bg-rose-700 disabled:opacity-60"
                      >
                        Reject
                      </button>
                    </div>
                  </div>
                )}

                {/* Decision Audit Trail */}
                {detail.decision_history.length > 0 && (
                  <div className="border-t border-slate-200 pt-3">
                    <h3 className="font-semibold uppercase tracking-wide text-slate-500">
                      Decision Audit Trail ({detail.decision_history.length})
                    </h3>
                    <ul className="mt-2 space-y-1.5">
                      {detail.decision_history.map((d) => (
                        <li
                          key={d.id}
                          className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-100 bg-slate-50 px-3 py-2"
                        >
                          <div>
                            <span className="font-semibold uppercase text-slate-900">
                              {d.decision}
                            </span>
                            {d.rationale && (
                              <span className="ml-2 text-slate-600">— {d.rationale}</span>
                            )}
                          </div>
                          <span className="font-mono text-[10px] text-slate-400">
                            {new Date(d.decided_at).toLocaleString()}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
