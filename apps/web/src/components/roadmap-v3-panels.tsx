"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Calendar, Loader2, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import {
  fetchQuarterlyRoadmap,
  patchOpportunityScoringApi,
  type OpportunityRecord,
  type RoadmapQuarter,
  type ScoringFramework,
} from "@/lib/api";

interface RoadmapV3PanelsProps {
  workspaceId: string;
  accessToken: string;
  opportunities: OpportunityRecord[];
  canMutate: boolean;
}

const QUARTERS: RoadmapQuarter[] = ["Q1", "Q2", "Q3", "Q4"];

export function RoadmapV3Panels({
  workspaceId,
  accessToken,
  opportunities,
  canMutate,
}: RoadmapV3PanelsProps) {
  const queryClient = useQueryClient();

  const [selectedOppId, setSelectedOppId] = useState<string>("");
  const [framework, setFramework] = useState<ScoringFramework>("ice");
  const [iceImpact, setIceImpact] = useState<string>("8");
  const [iceConfidence, setIceConfidence] = useState<string>("7");
  const [iceEase, setIceEase] = useState<string>("6");
  const [weightA, setWeightA] = useState<string>("60");
  const [scoreA, setScoreA] = useState<string>("8");
  const [weightB, setWeightB] = useState<string>("40");
  const [scoreB, setScoreB] = useState<string>("7");
  const [targetQuarter, setTargetQuarter] = useState<RoadmapQuarter | "">("Q1");
  const [strategicTheme, setStrategicTheme] = useState<string>("");

  const quarterlyQuery = useQuery({
    queryKey: ["roadmap-quarterly", workspaceId],
    queryFn: ({ signal }) => fetchQuarterlyRoadmap(workspaceId, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const activeOppId = selectedOppId || opportunities[0]?.id || "";

  const patchMutation = useMutation({
    mutationFn: () => {
      if (!activeOppId) {
        throw new Error("Select an opportunity first.");
      }
      return patchOpportunityScoringApi(
        workspaceId,
        activeOppId,
        {
          active_scoring_framework: framework,
          ice_inputs:
            framework === "ice"
              ? {
                  impact: iceImpact.trim() === "" ? null : Number(iceImpact),
                  confidence: iceConfidence.trim() === "" ? null : Number(iceConfidence),
                  ease: iceEase.trim() === "" ? null : Number(iceEase),
                }
              : undefined,
          weighted_inputs:
            framework === "weighted"
              ? {
                  criteria: [
                    {
                      name: "Customer Retention",
                      weight: Number(weightA) || 50,
                      score: scoreA.trim() === "" ? null : Number(scoreA),
                    },
                    {
                      name: "Strategic Fit",
                      weight: Number(weightB) || 50,
                      score: scoreB.trim() === "" ? null : Number(scoreB),
                    },
                  ],
                }
              : undefined,
          target_quarter: targetQuarter === "" ? null : targetQuarter,
          clear_target_quarter: targetQuarter === "",
          strategic_theme: strategicTheme.trim() || null,
        },
        accessToken,
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["opportunities", workspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["roadmap-quarterly", workspaceId] });
    },
  });

  const qData = quarterlyQuery.data;

  return (
    <div className="space-y-6">
      {/* FR-073: Multi-Framework Scoring & Quarter Assignment */}
      {opportunities.length > 0 && canMutate && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
            <div className="flex items-center gap-2">
              <SlidersHorizontal className="h-4 w-4 text-indigo-600" />
              <h2 className="text-sm font-semibold text-slate-900">
                Multi-Framework Scoring & Quarterly Scheduling (FR-073 / FR-074)
              </h2>
            </div>
            <div className="flex items-center gap-1 rounded-lg bg-slate-100 p-1">
              {(["rice", "ice", "weighted"] as const).map((fw) => (
                <button
                  key={fw}
                  type="button"
                  onClick={() => setFramework(fw)}
                  className={`rounded-md px-2.5 py-1 text-xs font-semibold uppercase transition ${
                    framework === fw
                      ? "bg-white text-indigo-700 shadow-xs"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {fw}
                </button>
              ))}
            </div>
          </div>

          <div className="mt-4 grid gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div className="sm:col-span-2">
              <label className="block font-medium text-slate-700">Opportunity</label>
              <select
                value={activeOppId}
                onChange={(e) => setSelectedOppId(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              >
                {opportunities.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.title}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700">Target Quarter</label>
              <select
                value={targetQuarter}
                onChange={(e) => setTargetQuarter(e.target.value as RoadmapQuarter | "")}
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              >
                <option value="">Unscheduled</option>
                {QUARTERS.map((q) => (
                  <option key={q} value={q}>
                    {q}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700">Strategic Theme</label>
              <input
                type="text"
                value={strategicTheme}
                onChange={(e) => setStrategicTheme(e.target.value)}
                placeholder="e.g., Enterprise Reliability"
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900"
              />
            </div>
          </div>

          {framework === "ice" && (
            <div className="mt-3 grid gap-3 text-xs sm:grid-cols-3">
              <div>
                <label className="block font-medium text-slate-700">ICE Impact (1–10)</label>
                <input
                  type="number"
                  min={1}
                  max={10}
                  step="0.5"
                  value={iceImpact}
                  onChange={(e) => setIceImpact(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="block font-medium text-slate-700">ICE Confidence (1–10)</label>
                <input
                  type="number"
                  min={1}
                  max={10}
                  step="0.5"
                  value={iceConfidence}
                  onChange={(e) => setIceConfidence(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="block font-medium text-slate-700">ICE Ease (1–10)</label>
                <input
                  type="number"
                  min={1}
                  max={10}
                  step="0.5"
                  value={iceEase}
                  onChange={(e) => setIceEase(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                />
              </div>
            </div>
          )}

          {framework === "weighted" && (
            <div className="mt-3 grid gap-3 text-xs sm:grid-cols-4">
              <div>
                <label className="block font-medium text-slate-700">Retention Weight</label>
                <input
                  type="number"
                  min={1}
                  value={weightA}
                  onChange={(e) => setWeightA(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="block font-medium text-slate-700">Retention Score (0–10)</label>
                <input
                  type="number"
                  min={0}
                  max={10}
                  step="0.5"
                  value={scoreA}
                  onChange={(e) => setScoreA(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="block font-medium text-slate-700">Strategic Weight</label>
                <input
                  type="number"
                  min={1}
                  value={weightB}
                  onChange={(e) => setWeightB(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="block font-medium text-slate-700">Strategic Score (0–10)</label>
                <input
                  type="number"
                  min={0}
                  max={10}
                  step="0.5"
                  value={scoreB}
                  onChange={(e) => setScoreB(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5"
                />
              </div>
            </div>
          )}

          {patchMutation.isError && (
            <div className="mt-3 flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-xs text-rose-700">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              {patchMutation.error instanceof Error
                ? patchMutation.error.message
                : "Failed to save scoring and schedule."}
            </div>
          )}

          <div className="mt-4 flex justify-end">
            <button
              type="button"
              disabled={patchMutation.isPending}
              onClick={() => patchMutation.mutate()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
            >
              {patchMutation.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              Save Framework & Quarter
            </button>
          </div>
        </section>
      )}

      {/* FR-074: Quarterly Roadmap Board */}
      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex items-center justify-between border-b border-slate-100 pb-3">
          <div className="flex items-center gap-2">
            <Calendar className="h-4 w-4 text-indigo-600" />
            <h2 className="text-sm font-semibold text-slate-900">
              Quarterly Roadmap Board (Q1–Q4 & Unscheduled)
            </h2>
          </div>
          {qData && (
            <span className="text-xs text-slate-500">{qData.total_count} total initiatives</span>
          )}
        </div>

        {quarterlyQuery.isLoading ? (
          <div className="mt-4 flex items-center gap-2 text-xs text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
            Loading quarterly roadmap lanes...
          </div>
        ) : qData ? (
          <div className="mt-4 grid gap-3 md:grid-cols-2 lg:grid-cols-5">
            {([
              ...QUARTERS.map((q) => ({ key: q, label: q, items: qData.quarters[q] ?? [] })),
              { key: "unscheduled", label: "Unscheduled", items: qData.unscheduled },
            ] as const).map((lane) => (
              <div
                key={lane.key}
                className="rounded-lg border border-slate-200 bg-slate-50/70 p-3"
              >
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-slate-800">{lane.label}</span>
                  <span className="rounded-full bg-white px-2 py-0.5 text-[10px] font-semibold text-slate-600">
                    {lane.items.length}
                  </span>
                </div>
                <div className="mt-2.5 space-y-2">
                  {lane.items.length === 0 ? (
                    <p className="text-[11px] text-slate-400">No items assigned</p>
                  ) : (
                    lane.items.map((opp) => {
                      const fw = opp.active_scoring_framework ?? "rice";
                      const scoreVal =
                        fw === "ice"
                          ? opp.ice_score
                          : fw === "weighted"
                            ? opp.weighted_score
                            : opp.latest_score?.rice_score;
                      return (
                        <div
                          key={opp.id}
                          className="rounded-md border border-slate-200 bg-white p-2.5 text-[11px] shadow-2xs"
                        >
                          <p className="font-semibold text-slate-900">{opp.title}</p>
                          <div className="mt-1.5 flex flex-wrap items-center gap-1">
                            <span className="rounded bg-indigo-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase text-indigo-700">
                              {fw} {scoreVal !== null && scoreVal !== undefined ? scoreVal.toFixed(1) : "—"}
                            </span>
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] capitalize text-slate-600">
                              {opp.status}
                            </span>
                            {opp.strategic_theme && (
                              <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-700">
                                {opp.strategic_theme}
                              </span>
                            )}
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            ))}
          </div>
        ) : null}
      </section>
    </div>
  );
}
