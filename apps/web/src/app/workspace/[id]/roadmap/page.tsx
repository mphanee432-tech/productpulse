"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Calculator,
  CheckCircle2,
  Edit3,
  History,
  Layers,
  Lightbulb,
  Loader2,
  X,
} from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import { RoadmapV3Panels } from "@/components/roadmap-v3-panels";
import { useWorkspace } from "@/components/workspace-shell";
import {
  fetchOpportunityDetail,
  fetchWorkspaceOpportunities,
  scoreOpportunityApi,
  type OpportunityRecord,
  type OpportunityStatus,
} from "@/lib/api";

const IMPACT_OPTIONS = [
  { value: 0.25, label: "0.25 — Minimal" },
  { value: 0.5, label: "0.50 — Low" },
  { value: 1.0, label: "1.00 — Medium" },
  { value: 2.0, label: "2.00 — High" },
  { value: 3.0, label: "3.00 — Massive" },
];

export default function WorkspaceRoadmapPage() {
  const { accessToken } = useAuth();
  const { workspace, workspaceId } = useWorkspace();
  const queryClient = useQueryClient();

  const [statusFilter, setStatusFilter] = useState<OpportunityStatus | "">("");
  const [editingOpp, setEditingOpp] = useState<OpportunityRecord | null>(null);

  const [reachInput, setReachInput] = useState<string>("");
  const [reachUnit, setReachUnit] = useState<string>("accounts");
  const [reachPeriod, setReachPeriod] = useState<string>("quarter");
  const [impactInput, setImpactInput] = useState<string>("2");
  const [confidenceInput, setConfidenceInput] = useState<string>("0.8");
  const [effortInput, setEffortInput] = useState<string>("");
  const [assumptionsInput, setAssumptionsInput] = useState<string>("");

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
    queryKey: ["opportunity-detail", workspaceId, editingOpp?.id ?? null],
    queryFn: ({ signal }) =>
      fetchOpportunityDetail(workspaceId, editingOpp!.id, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId && editingOpp?.id),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const scoreMutation = useMutation({
    mutationFn: () =>
      scoreOpportunityApi(
        workspaceId,
        editingOpp!.id,
        {
          reach: reachInput.trim() === "" ? null : Number(reachInput),
          reach_unit: reachUnit.trim() || "accounts",
          reach_period: reachPeriod.trim() || "quarter",
          impact: impactInput.trim() === "" ? null : Number(impactInput),
          confidence: confidenceInput.trim() === "" ? null : Number(confidenceInput),
          effort: effortInput.trim() === "" ? null : Number(effortInput),
          assumptions: assumptionsInput.trim(),
        },
        accessToken,
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["opportunities", workspaceId] });
      void queryClient.invalidateQueries({
        queryKey: ["opportunity-detail", workspaceId, editingOpp?.id ?? null],
      });
    },
  });

  function openRiceModal(opp: OpportunityRecord) {
    const s = opp.latest_score;
    setEditingOpp(opp);
    setReachInput(s?.reach !== null && s?.reach !== undefined ? String(s.reach) : "");
    setReachUnit(s?.reach_unit ?? "accounts");
    setReachPeriod(s?.reach_period ?? "quarter");
    setImpactInput(s?.impact !== null && s?.impact !== undefined ? String(s.impact) : "2");
    setConfidenceInput(
      s?.confidence !== null && s?.confidence !== undefined ? String(s.confidence) : "0.8",
    );
    setEffortInput(s?.effort !== null && s?.effort !== undefined ? String(s.effort) : "");
    setAssumptionsInput(s?.assumptions ?? "");
    scoreMutation.reset();
  }

  function handleSaveScore(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!editingOpp || !canMutate) return;
    scoreMutation.mutate();
  }

  const data = listQuery.data;
  const items = data?.items ?? [];
  const scoredItems = items.filter(
    (o) => o.latest_score && o.latest_score.rice_score !== null,
  );
  const needsEstimateItems = items.filter(
    (o) => !o.latest_score || o.latest_score.rice_score === null,
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">RICE Prioritization Roadmap</h1>
          <p className="text-sm text-slate-500">
            100% deterministic RICE scoring (<code>(Reach × Impact × Confidence) / Effort</code>)
            for <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>
            .
          </p>
        </div>
        <Link
          href={`/workspace/${workspaceId}/opportunities`}
          className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
        >
          <Lightbulb className="h-3.5 w-3.5" />
          Discover Opportunities
        </Link>
      </div>

      {/* Summary Strip (including North Star Metric: Approved Decisions) */}
      {data && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
              Total Opportunities
            </p>
            <p className="mt-1.5 text-2xl font-bold text-slate-900">
              {data.scored_count + data.needs_estimate_count}
            </p>
          </div>
          <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-4 shadow-xs">
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-emerald-700">
              <span>Approved Decisions (North Star)</span>
              <CheckCircle2 className="h-4 w-4 text-emerald-600" />
            </div>
            <p className="mt-1.5 text-2xl font-bold text-emerald-900">{data.approved_count}</p>
          </div>
          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
              RICE Scored
            </p>
            <p className="mt-1.5 text-2xl font-bold text-slate-900">{data.scored_count}</p>
          </div>
          <div className="rounded-xl border border-amber-200 bg-amber-50/40 p-4 shadow-xs">
            <p className="text-[11px] font-semibold uppercase tracking-wide text-amber-800">
              Needs Estimate
            </p>
            <p className="mt-1.5 text-2xl font-bold text-amber-900">
              {data.needs_estimate_count}
            </p>
          </div>
        </div>
      )}

      {/* Status Filter Pills */}
      <div className="flex flex-wrap items-center gap-2">
        {(["", "approved", "proposed", "deferred", "rejected"] as const).map((st) => (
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

      {/* Ranked Table */}
      {listQuery.isLoading ? (
        <div className="flex items-center gap-2 rounded-xl border border-slate-200 bg-white p-6 text-xs text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-600" /> Loading prioritized roadmap...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <Layers className="mx-auto h-8 w-8 text-slate-400" />
          <p className="mt-3 text-sm font-semibold text-slate-900">No opportunities in this view</p>
          <p className="mt-1 text-xs text-slate-500">
            Discover opportunities in the Opportunity Hub to score and rank them here.
          </p>
        </div>
      ) : (
        <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-4 py-2.5 font-medium">Rank / RICE</th>
                  <th className="px-4 py-2.5 font-medium">Opportunity</th>
                  <th className="px-4 py-2.5 font-medium">Status</th>
                  <th className="px-4 py-2.5 font-medium">Reach</th>
                  <th className="px-4 py-2.5 font-medium">Impact</th>
                  <th className="px-4 py-2.5 font-medium">Conf.</th>
                  <th className="px-4 py-2.5 font-medium">Effort (PM)</th>
                  <th className="px-4 py-2.5 font-medium">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-slate-700">
                {scoredItems.map((opp, idx) => {
                  const s = opp.latest_score!;
                  return (
                    <tr key={opp.id} className="hover:bg-slate-50/70">
                      <td className="px-4 py-3 font-mono font-bold text-slate-900">
                        #{idx + 1} · {s.rice_score?.toFixed(2)}
                      </td>
                      <td className="px-4 py-3">
                        <p className="font-semibold text-slate-900">{opp.title}</p>
                        <p className="text-[11px] text-slate-500">{s.assumptions || "—"}</p>
                      </td>
                      <td className="px-4 py-3 capitalize">{opp.status}</td>
                      <td className="px-4 py-3">
                        {s.reach} {s.reach_unit}/{s.reach_period}
                      </td>
                      <td className="px-4 py-3">{s.impact}</td>
                      <td className="px-4 py-3">{s.confidence}</td>
                      <td className="px-4 py-3">{s.effort}</td>
                      <td className="px-4 py-3">
                        <button
                          type="button"
                          onClick={() => openRiceModal(opp)}
                          className="inline-flex items-center gap-1 rounded border border-slate-200 px-2.5 py-1 font-medium text-indigo-600 hover:bg-indigo-50"
                        >
                          <Edit3 className="h-3 w-3" />
                          {canMutate ? "Edit RICE" : "History"}
                        </button>
                      </td>
                    </tr>
                  );
                })}

                {needsEstimateItems.length > 0 && (
                  <tr className="bg-amber-50/60">
                    <td
                      colSpan={8}
                      className="px-4 py-2 text-[11px] font-semibold uppercase tracking-wide text-amber-800"
                    >
                      Needs Estimate ({needsEstimateItems.length}) — Missing Reach or Effort (never
                      fabricated)
                    </td>
                  </tr>
                )}

                {needsEstimateItems.map((opp) => {
                  const s = opp.latest_score;
                  return (
                    <tr key={opp.id} className="bg-amber-50/20 hover:bg-amber-50/40">
                      <td className="px-4 py-3">
                        <span className="rounded border border-dashed border-amber-300 bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                          Needs Estimate
                        </span>
                      </td>
                      <td className="px-4 py-3">
                        <p className="font-semibold text-slate-900">{opp.title}</p>
                        <p className="text-[11px] text-slate-500">{s?.assumptions || "—"}</p>
                      </td>
                      <td className="px-4 py-3 capitalize">{opp.status}</td>
                      <td className="px-4 py-3">{s?.reach ?? "—"}</td>
                      <td className="px-4 py-3">{s?.impact ?? "—"}</td>
                      <td className="px-4 py-3">{s?.confidence ?? "—"}</td>
                      <td className="px-4 py-3">{s?.effort ?? "—"}</td>
                      <td className="px-4 py-3">
                        <button
                          type="button"
                          onClick={() => openRiceModal(opp)}
                          className="inline-flex items-center gap-1 rounded border border-amber-300 bg-white px-2.5 py-1 font-medium text-amber-900 hover:bg-amber-50"
                        >
                          <Calculator className="h-3 w-3" />
                          {canMutate ? "Add Estimate" : "Inspect"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* V3-S4: Multi-Framework Scoring (ICE/Weighted) & Quarterly Roadmap Board */}
      <RoadmapV3Panels
        workspaceId={workspaceId}
        accessToken={accessToken ?? ""}
        opportunities={items}
        canMutate={canMutate}
      />

      {/* Edit RICE Assumptions Modal + Revision History */}
      {editingOpp && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
          onClick={() => setEditingOpp(null)}
        >
          <div
            className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-2 border-b border-slate-200 pb-3">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">
                  Deterministic RICE Assumptions
                </h2>
                <p className="text-xs text-slate-500">{editingOpp.title}</p>
              </div>
              <button
                type="button"
                onClick={() => setEditingOpp(null)}
                className="rounded p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {canMutate && (
              <form onSubmit={handleSaveScore} className="mt-4 space-y-3 text-xs">
                <div className="grid grid-cols-3 gap-2">
                  <div>
                    <label className="block font-medium text-slate-700">Reach (&gt;= 0)</label>
                    <input
                      type="number"
                      step="any"
                      min="0"
                      value={reachInput}
                      onChange={(e) => setReachInput(e.target.value)}
                      placeholder="e.g., 80"
                      className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="block font-medium text-slate-700">Unit</label>
                    <input
                      type="text"
                      value={reachUnit}
                      onChange={(e) => setReachUnit(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="block font-medium text-slate-700">Period</label>
                    <input
                      type="text"
                      value={reachPeriod}
                      onChange={(e) => setReachPeriod(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-3 gap-2">
                  <div>
                    <label className="block font-medium text-slate-700">Impact</label>
                    <select
                      value={impactInput}
                      onChange={(e) => setImpactInput(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5"
                    >
                      {IMPACT_OPTIONS.map((opt) => (
                        <option key={opt.value} value={String(opt.value)}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block font-medium text-slate-700">Confidence (0–1)</label>
                    <input
                      type="number"
                      step="0.05"
                      min="0"
                      max="1"
                      value={confidenceInput}
                      onChange={(e) => setConfidenceInput(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="block font-medium text-slate-700">Effort (PM &gt; 0)</label>
                    <input
                      type="number"
                      step="0.25"
                      min="0.01"
                      value={effortInput}
                      onChange={(e) => setEffortInput(e.target.value)}
                      placeholder="e.g., 1.5"
                      className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                    />
                  </div>
                </div>

                <div>
                  <label className="block font-medium text-slate-700">Assumptions</label>
                  <textarea
                    rows={2}
                    value={assumptionsInput}
                    onChange={(e) => setAssumptionsInput(e.target.value)}
                    placeholder="Document Reach/Effort assumptions for this revision..."
                    className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                  />
                </div>

                {scoreMutation.isError && (
                  <div className="flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-rose-800">
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                    <span>
                      {scoreMutation.error instanceof Error
                        ? scoreMutation.error.message
                        : "Score update failed."}
                    </span>
                  </div>
                )}

                <div className="flex justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setEditingOpp(null)}
                    className="rounded-lg border border-slate-200 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Close
                  </button>
                  <button
                    type="submit"
                    disabled={scoreMutation.isPending}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-1.5 font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                  >
                    {scoreMutation.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                    Save RICE Revision
                  </button>
                </div>
              </form>
            )}

            {/* Score Revision History */}
            <div className="mt-5 border-t border-slate-200 pt-4 text-xs">
              <div className="flex items-center gap-1.5 font-semibold text-slate-700">
                <History className="h-3.5 w-3.5 text-indigo-600" />
                Score Revision History ({detailQuery.data?.score_history.length ?? 0})
              </div>
              {detailQuery.isLoading ? (
                <p className="mt-2 text-slate-400">Loading revision history...</p>
              ) : (
                <ul className="mt-2 space-y-1.5">
                  {(detailQuery.data?.score_history ?? []).map((rev) => (
                    <li
                      key={rev.id}
                      className="rounded-lg border border-slate-100 bg-slate-50 px-3 py-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono font-bold text-slate-900">
                          {rev.rice_score !== null ? `RICE ${rev.rice_score.toFixed(2)}` : "Needs Estimate"}
                        </span>
                        <span className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-500">
                          {rev.source}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] text-slate-600">
                        R={rev.reach ?? "?"} · I={rev.impact ?? "?"} · C={rev.confidence ?? "?"} · E=
                        {rev.effort ?? "?"}
                      </p>
                      {rev.assumptions && (
                        <p className="mt-0.5 text-[11px] italic text-slate-500">
                          {rev.assumptions}
                        </p>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
