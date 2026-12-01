"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, FlaskConical, GitBranch, Loader2, Sparkles } from "lucide-react";
import { generateOpportunityOstApi, type OpportunityDetailResponse } from "@/lib/api";

interface OpportunityOstPanelProps {
  workspaceId: string;
  opportunity: OpportunityDetailResponse;
  accessToken: string;
  canMutate: boolean;
}

export function OpportunityOstPanel({
  workspaceId,
  opportunity,
  accessToken,
  canMutate,
}: OpportunityOstPanelProps) {
  const queryClient = useQueryClient();

  const ostMutation = useMutation({
    mutationFn: () =>
      generateOpportunityOstApi(workspaceId, opportunity.id, undefined, accessToken),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["opportunity-detail", workspaceId, opportunity.id],
      });
      void queryClient.invalidateQueries({ queryKey: ["opportunities", workspaceId] });
    },
  });

  const ost = opportunity.ost_tree ?? null;

  return (
    <div className="rounded-lg border border-indigo-200/70 bg-indigo-50/30 p-3.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <GitBranch className="h-4 w-4 text-indigo-600" />
          <h3 className="font-semibold text-slate-900">
            Solution Hypotheses & Opportunity Solution Tree (FR-066 / FR-067)
          </h3>
        </div>
        {canMutate && (
          <button
            type="button"
            disabled={ostMutation.isPending}
            onClick={() => ostMutation.mutate()}
            className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
          >
            {ostMutation.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" />
            )}
            {ost ? "Regenerate OST" : "Generate Solutions & OST"}
          </button>
        )}
      </div>

      {ostMutation.isError && (
        <div className="mt-2 flex items-center gap-1.5 rounded bg-rose-50 p-2 text-[11px] text-rose-700">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          {ostMutation.error instanceof Error
            ? ostMutation.error.message
            : "Failed to generate OST."}
        </div>
      )}

      {!ost ? (
        <p className="mt-2 text-[11px] text-slate-500">
          No Opportunity Solution Tree generated yet.{" "}
          {canMutate
            ? "Click 'Generate Solutions & OST' to map Outcome -> Opportunity -> Solution Hypotheses -> Validation Experiments."
            : "Ask a workspace PM or Admin to generate solution hypotheses."}
        </p>
      ) : (
        <div className="mt-3 space-y-3">
          <div className="rounded-md border border-indigo-100 bg-white p-2.5">
            <p className="text-[10px] font-semibold uppercase tracking-wide text-indigo-600">
              Desired Outcome
            </p>
            <p className="mt-0.5 font-medium text-slate-900">{ost.desired_outcome}</p>
          </div>

          <div className="space-y-2">
            <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">
              Solution Hypotheses ({ost.solution_hypotheses.length})
            </p>
            {ost.solution_hypotheses.map((sol) => {
              const linkedExps = ost.proposed_experiments.filter(
                (exp) => exp.solution_id === sol.id,
              );
              return (
                <div
                  key={sol.id}
                  className="rounded-md border border-slate-200 bg-white p-2.5 shadow-2xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <p className="font-semibold text-slate-900">{sol.title}</p>
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                      {sol.id}
                    </span>
                  </div>
                  <p className="mt-1 text-[11px] text-slate-600">{sol.description}</p>
                  {sol.expected_benefits.length > 0 && (
                    <p className="mt-1 text-[11px] text-emerald-700">
                      <strong>Benefits:</strong> {sol.expected_benefits.join("; ")}
                    </p>
                  )}
                  {sol.risks.length > 0 && (
                    <p className="mt-0.5 text-[11px] text-rose-700">
                      <strong>Risks:</strong> {sol.risks.join("; ")}
                    </p>
                  )}
                  {linkedExps.length > 0 && (
                    <div className="mt-2 space-y-1 border-t border-slate-100 pt-1.5">
                      {linkedExps.map((exp) => (
                        <div
                          key={exp.id}
                          className="flex items-start gap-1.5 rounded bg-amber-50/70 p-1.5 text-[11px] text-amber-950"
                        >
                          <FlaskConical className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
                          <div>
                            <span className="font-semibold">Experiment ({exp.method}):</span>{" "}
                            {exp.hypothesis}{" "}
                            <span className="text-amber-800">
                              [Metric: {exp.success_metric}]
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
