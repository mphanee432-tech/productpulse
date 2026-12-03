"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Cpu,
  KeyRound,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import {
  createWorkspaceApprovalApi,
  decideWorkspaceApprovalApi,
  editWorkspaceApprovalApi,
  fetchControlCenterOverview,
  fetchControlCenterRunDetail,
  fetchWorkspaceApprovals,
  resumeInvestigationApi,
  type ControlCenterRunSummary,
  type GovernanceActionType,
} from "@/lib/api";

function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) {
    return "—";
  }
  if (ms >= 1000) {
    return `${(ms / 1000).toFixed(2)}s`;
  }
  return `${Math.round(ms)} ms`;
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return iso;
  }
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function statusBadgeClass(status: string): string {
  const upper = status.toUpperCase();
  if (upper === "COMPLETED") {
    return "border-emerald-200 bg-emerald-50 text-emerald-800";
  }
  if (upper === "PARTIAL" || upper === "COMPLETED_WITH_WARNINGS") {
    return "border-amber-200 bg-amber-50 text-amber-800";
  }
  if (upper === "FAILED") {
    return "border-rose-200 bg-rose-50 text-rose-800";
  }
  return "border-indigo-200 bg-indigo-50 text-indigo-800";
}

export default function AgentControlCenterPage() {
  const { accessToken } = useAuth();
  const { workspaceId, workspace } = useWorkspace();
  const queryClient = useQueryClient();

  const canDecideApprovals = workspace?.role === "admin" || workspace?.role === "pm";
  const canResumeRuns =
    workspace?.role === "admin" || workspace?.role === "pm" || workspace?.role === "analyst";

  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [modeFilter, setModeFilter] = useState<string>("all");
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  // HITL Approval Queue state
  const [showProposeForm, setShowProposeForm] = useState<boolean>(false);
  const [actionType, setActionType] = useState<GovernanceActionType>("create_github_issue_draft");
  const [actionTitle, setActionTitle] = useState<string>("");
  const [actionNotes, setActionNotes] = useState<string>("");
  const [ghTargetRepo, setGhTargetRepo] = useState<string>("");
  const [ghLabels, setGhLabels] = useState<string>("");
  const [rationaleById, setRationaleById] = useState<Record<string, string>>({});

  const approvalsQuery = useQuery({
    queryKey: ["workspace-approvals", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceApprovals(workspaceId, accessToken ?? "", signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 20_000,
    refetchOnWindowFocus: false,
  });

  const proposeMutation = useMutation({
    mutationFn: () => {
      const payloadJson: Record<string, unknown> =
        actionType === "create_github_issue"
          ? {
            target_repo: ghTargetRepo.trim(),
            title: actionTitle.trim(),
            body: actionNotes.trim() || actionTitle.trim(),
            labels: ghLabels
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean),
          }
          : {
            summary: actionNotes.trim() || actionTitle.trim(),
            proposed_via: "control_center_ui",
          };
      return createWorkspaceApprovalApi(
        workspaceId,
        {
          action_type: actionType,
          title: actionTitle.trim(),
          payload_json: payloadJson,
        },
        accessToken ?? "",
      );
    },
    onSuccess: () => {
      setActionTitle("");
      setActionNotes("");
      setGhTargetRepo("");
      setGhLabels("");
      setShowProposeForm(false);
      void queryClient.invalidateQueries({ queryKey: ["workspace-approvals", workspaceId] });
    },
  });

  const decideMutation = useMutation({
    mutationFn: (args: {
      approvalId: string;
      decision: "approve" | "reject";
      payloadHash: string;
      rationale: string;
    }) =>
      decideWorkspaceApprovalApi(
        workspaceId,
        args.approvalId,
        {
          decision: args.decision,
          payload_hash: args.payloadHash,
          rationale: args.rationale,
        },
        accessToken ?? "",
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["workspace-approvals", workspaceId] });
    },
  });

  const resumeMutation = useMutation({
    mutationFn: (investigationId: string) =>
      resumeInvestigationApi(workspaceId, investigationId, accessToken ?? ""),
    onSuccess: (_data, investigationId) => {
      void queryClient.invalidateQueries({ queryKey: ["control-center", workspaceId] });
      void queryClient.invalidateQueries({
        queryKey: ["control-center-run", workspaceId, investigationId],
      });
    },
  });

  const [editingApprovalId, setEditingApprovalId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState<string>("");
  const [editNotes, setEditNotes] = useState<string>("");
  const [editRationale, setEditRationale] = useState<string>("");

  const editApprovalMutation = useMutation({
    mutationFn: (vars: {
      approvalId: string;
      title: string;
      notes: string;
      rationale: string;
      basePayload: Record<string, unknown>;
    }) =>
      editWorkspaceApprovalApi(
        workspaceId,
        vars.approvalId,
        {
          title: vars.title.trim() || undefined,
          payload_json: {
            ...vars.basePayload,
            summary: vars.notes.trim() || "Revised proposal payload",
          },
          rationale: vars.rationale.trim(),
        },
        accessToken ?? "",
      ),
    onSuccess: () => {
      setEditingApprovalId(null);
      setEditTitle("");
      setEditNotes("");
      setEditRationale("");
      void queryClient.invalidateQueries({ queryKey: ["workspace-approvals", workspaceId] });
    },
  });

  function handleProposeSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (actionTitle.trim().length < 3) {
      return;
    }
    proposeMutation.mutate();
  }

  const overviewQuery = useQuery({
    queryKey: ["control-center", workspaceId, statusFilter, modeFilter],
    queryFn: ({ signal }) =>
      fetchControlCenterOverview(
        workspaceId,
        accessToken ?? "",
        { status: statusFilter, execution_mode: modeFilter },
        signal,
      ),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 20_000,
    refetchOnWindowFocus: false,
  });

  const overview = overviewQuery.data ?? null;
  const runs = overview?.recent_runs ?? [];
  const activeRunId =
    selectedRunId && runs.some((r) => r.id === selectedRunId)
      ? selectedRunId
      : (runs[0]?.id ?? null);

  const runDetailQuery = useQuery({
    queryKey: ["control-center-run", workspaceId, activeRunId],
    queryFn: ({ signal }) =>
      fetchControlCenterRunDetail(workspaceId, activeRunId ?? "", accessToken ?? "", signal),
    enabled: Boolean(accessToken && workspaceId && activeRunId),
    staleTime: 20_000,
    refetchOnWindowFocus: false,
  });

  const completionRate =
    overview && overview.total_runs > 0
      ? ((overview.completed_runs / overview.total_runs) * 100).toFixed(1)
      : "—";

  const detail = runDetailQuery.data ?? null;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Activity className="h-5 w-5 text-indigo-600" />
            <h1 className="text-xl font-bold tracking-tight text-slate-900">
              Agent Control Center
            </h1>
          </div>
          <p className="mt-1 text-sm text-slate-600">
            Workspace-scoped operational telemetry, sanitized execution timelines, and deterministic
            governance checks across investigation runs.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void overviewQuery.refetch()}
          disabled={overviewQuery.isFetching}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-60"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${overviewQuery.isFetching ? "animate-spin" : ""}`}
          />
          Refresh
        </button>
      </div>

      {/* KPI Strip */}
      {overviewQuery.isLoading ? (
        <div className="flex items-center justify-center rounded-xl border border-slate-200 bg-white py-12 text-sm text-slate-500">
          <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
          Loading workspace telemetry...
        </div>
      ) : overviewQuery.isError || !overview ? (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700">
          Failed to load Agent Control Center telemetry. Please try refreshing.
        </div>
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-6">
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <p className="text-xs font-medium text-slate-500">Total Runs</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{overview.total_runs}</p>
              <p className="mt-0.5 text-[11px] text-slate-500">
                {overview.mode_breakdown.multi_agent} multi · {overview.mode_breakdown.single_agent}{" "}
                single
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <p className="text-xs font-medium text-slate-500">Completion Rate</p>
              <p className="mt-1 text-2xl font-bold text-emerald-700">
                {completionRate === "—" ? "—" : `${completionRate}%`}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-500">
                {overview.completed_runs} ok · {overview.partial_runs} partial ·{" "}
                {overview.failed_runs} failed
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <p className="text-xs font-medium text-slate-500">P50 / P95 Latency</p>
              <p className="mt-1 text-lg font-bold text-slate-900">
                {formatMs(overview.p50_latency_ms)} / {formatMs(overview.p95_latency_ms)}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-500">Measured runs</p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <p className="text-xs font-medium text-slate-500">Total Tokens</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">
                {overview.total_tokens.toLocaleString()}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-500">
                {overview.total_llm_calls} LLM calls
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <p className="text-xs font-medium text-slate-500">Retries &amp; Escalations</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{overview.total_retries}</p>
              <p className="mt-0.5 text-[11px] text-slate-500">
                {overview.repeated_failure_escalations} same-failure stops
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <p className="text-xs font-medium text-slate-500">Cost Telemetry</p>
              <p className="mt-1 text-lg font-bold text-slate-900">
                {overview.cost_usd_total !== null
                  ? `$${overview.cost_usd_total.toFixed(4)}`
                  : "Free Tier"}
              </p>
              <p className="mt-0.5 font-mono text-[10px] text-slate-500">{overview.cost_status}</p>
            </div>
          </div>

          {/* Failure Categories Breakdown (if any) */}
          {Object.keys(overview.failure_categories).length > 0 && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-amber-200 bg-amber-50/70 px-4 py-2.5 text-xs text-amber-900">
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
              <span className="font-semibold">Loop Exit / Failure Breakdown:</span>
              {Object.entries(overview.failure_categories).map(([cat, count]) => (
                <span
                  key={cat}
                  className="rounded-full border border-amber-300 bg-white px-2.5 py-0.5 font-mono text-[11px]"
                >
                  {cat}: {count}
                </span>
              ))}
            </div>
          )}

          {/* Filters */}
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-1.5 text-xs">
              <span className="font-medium text-slate-600">Status:</span>
              {["all", "COMPLETED", "PARTIAL", "FAILED"].map((st) => (
                <button
                  key={st}
                  type="button"
                  onClick={() => setStatusFilter(st)}
                  className={`rounded-full px-3 py-1 text-xs font-medium transition ${statusFilter === st
                      ? "bg-indigo-600 text-white"
                      : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-100"
                    }`}
                >
                  {st === "all" ? "All" : st}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-1.5 text-xs">
              <span className="font-medium text-slate-600">Mode:</span>
              {["all", "multi_agent", "fixed_workflow", "single_agent"].map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setModeFilter(m)}
                  className={`rounded-full px-3 py-1 text-xs font-medium transition ${modeFilter === m
                      ? "bg-slate-900 text-white"
                      : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-100"
                    }`}
                >
                  {m === "all" ? "All Modes" : m}
                </button>
              ))}
            </div>
          </div>

          {/* Runs List + Sanitized Inspector */}
          {runs.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
              <Cpu className="mx-auto h-8 w-8 text-slate-400" />
              <h2 className="mt-3 text-sm font-semibold text-slate-900">
                No matching agent runs found
              </h2>
              <p className="mt-1 text-xs text-slate-500">
                Run an AI Investigation in this workspace to inspect execution timelines, loop
                guardrails, and token telemetry here.
              </p>
            </div>
          ) : (
            <div className="grid gap-6 lg:grid-cols-12">
              {/* Left Rail: Recent Runs */}
              <div className="space-y-2.5 lg:col-span-5">
                {runs.map((run: ControlCenterRunSummary) => {
                  const isSelected = run.id === activeRunId;
                  return (
                    <button
                      key={run.id}
                      type="button"
                      onClick={() => setSelectedRunId(run.id)}
                      className={`w-full rounded-xl border p-3.5 text-left transition ${isSelected
                          ? "border-indigo-500 bg-indigo-50/40 ring-1 ring-indigo-500"
                          : "border-slate-200 bg-white hover:border-slate-300"
                        }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <p className="line-clamp-2 text-xs font-semibold text-slate-900">
                          {run.query}
                        </p>
                        <span
                          className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${statusBadgeClass(run.status)}`}
                        >
                          {run.status}
                        </span>
                      </div>
                      <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-700">
                          {run.execution_mode}
                        </span>
                        <span>{formatMs(run.total_latency_ms)}</span>
                        <span>·</span>
                        <span>{run.llm_calls} LLM</span>
                        <span>·</span>
                        <span>{run.retries} retries</span>
                      </div>
                      <p className="mt-1.5 text-[10px] text-slate-400">
                        {formatDateTime(run.created_at)}
                      </p>
                    </button>
                  );
                })}
              </div>

              {/* Right Panel: Sanitized Run Inspector */}
              <div className="space-y-4 lg:col-span-7">
                {runDetailQuery.isLoading || !detail ? (
                  <div className="flex items-center justify-center rounded-xl border border-slate-200 bg-white py-16 text-sm text-slate-500">
                    <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
                    Loading sanitized execution trace...
                  </div>
                ) : (
                  <>
                    {/* Run Metadata Card */}
                    <div className="rounded-xl border border-slate-200 bg-white p-5">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <h2 className="text-sm font-bold text-slate-900">{detail.query}</h2>
                        <div className="flex items-center gap-2">
                          {canResumeRuns &&
                            (detail.status.toUpperCase() === "INTERRUPTED" ||
                              detail.status.toUpperCase() === "WAITING_APPROVAL") && (
                              <button
                                type="button"
                                disabled={resumeMutation.isPending}
                                onClick={() => resumeMutation.mutate(detail.id)}
                                className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                              >
                                {resumeMutation.isPending ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  <Play className="h-3.5 w-3.5" />
                                )}
                                Resume
                              </button>
                            )}
                          <span
                            className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold ${statusBadgeClass(detail.status)}`}
                          >
                            {detail.status}
                          </span>
                        </div>
                      </div>
                      <div className="mt-3 grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
                        <div>
                          <p className="text-[11px] text-slate-500">Mode</p>
                          <p className="font-mono font-semibold text-slate-800">
                            {detail.execution_mode}
                          </p>
                        </div>
                        <div>
                          <p className="text-[11px] text-slate-500">Latency</p>
                          <p className="font-semibold text-slate-800">
                            {formatMs(detail.total_latency_ms)}
                          </p>
                        </div>
                        <div>
                          <p className="text-[11px] text-slate-500">Loop Exit</p>
                          <p className="font-mono font-semibold text-slate-800">
                            {detail.loop_exit_reason ?? "—"}
                          </p>
                        </div>
                        <div>
                          <p className="text-[11px] text-slate-500">Provider / Model</p>
                          <p className="truncate font-mono text-[11px] font-semibold text-slate-800">
                            {detail.provider ?? "—"} / {detail.actual_model ?? "—"}
                          </p>
                        </div>
                      </div>
                      {detail.frozen_nodes_reused.length > 0 && (
                        <div className="mt-3 flex flex-wrap items-center gap-1.5 text-xs">
                          <span className="text-slate-500">Frozen Nodes Reused:</span>
                          {detail.frozen_nodes_reused.map((n) => (
                            <span
                              key={n}
                              className="rounded bg-indigo-50 px-2 py-0.5 font-mono text-[11px] text-indigo-700"
                            >
                              {n}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* Governance Checklist */}
                    <div className="rounded-xl border border-slate-200 bg-white p-5">
                      <div className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                        <ShieldCheck className="h-4 w-4 text-indigo-600" />
                        Governance Verification
                      </div>
                      <div className="mt-3 grid gap-2 sm:grid-cols-2">
                        {[
                          {
                            label: "Workspace Access & RLS Verified",
                            ok: detail.governance.workspace_access_verified,
                          },
                          {
                            label: "Evidence Citations Validated",
                            ok: detail.governance.citations_validated,
                          },
                          {
                            label: "HLG-03 Runtime Budget Respected",
                            ok: detail.governance.budget_respected,
                          },
                          {
                            label: "Causal & Provenance Guardrails Passed",
                            ok: detail.governance.guardrails_passed,
                          },
                        ].map((item) => (
                          <div
                            key={item.label}
                            className="flex items-center gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs"
                          >
                            {item.ok ? (
                              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                            ) : (
                              <XCircle className="h-4 w-4 shrink-0 text-amber-600" />
                            )}
                            <span className="font-medium text-slate-700">{item.label}</span>
                          </div>
                        ))}
                      </div>
                      {detail.governance.warnings.length > 0 && (
                        <ul className="mt-3 list-disc space-y-1 pl-5 text-xs text-amber-800">
                          {detail.governance.warnings.map((w, idx) => (
                            <li key={idx}>{w}</li>
                          ))}
                        </ul>
                      )}
                    </div>

                    {/* Sanitized Execution Timeline */}
                    <div className="rounded-xl border border-slate-200 bg-white p-5">
                      <div className="flex items-center justify-between">
                        <h3 className="text-sm font-semibold text-slate-900">
                          Sanitized Execution Timeline ({detail.timeline.length} events)
                        </h3>
                        <span className="text-[11px] text-slate-400">
                          Prompts &amp; secrets stripped
                        </span>
                      </div>
                      {detail.timeline.length === 0 ? (
                        <p className="mt-2 text-xs text-slate-500">
                          No step events persisted (non-streaming run or pending events).
                        </p>
                      ) : (
                        <ol className="mt-3 space-y-2.5">
                          {detail.timeline.map((step) => (
                            <li
                              key={step.sequence}
                              className="flex items-start justify-between gap-3 rounded-lg border border-slate-100 bg-slate-50/70 px-3 py-2.5 text-xs"
                            >
                              <div className="min-w-0">
                                <div className="flex items-center gap-2">
                                  <span className="font-mono text-[10px] font-semibold text-slate-400">
                                    #{step.sequence}
                                  </span>
                                  <span className="font-semibold text-slate-900">{step.stage}</span>
                                  <span className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                                    {step.status}
                                  </span>
                                </div>
                                <p className="mt-1 text-slate-600">{step.summary}</p>
                              </div>
                              <div className="shrink-0 text-right text-[10px] text-slate-400">
                                <p className="inline-flex items-center gap-1">
                                  <Clock className="h-3 w-3" />
                                  {step.elapsed_ms !== null ? `+${formatMs(step.elapsed_ms)}` : "t0"}
                                </p>
                              </div>
                            </li>
                          ))}
                        </ol>
                      )}
                    </div>
                  </>
                )}
              </div>
            </div>
          )}
        </>
      )}

      {/* Human Approval Queue (POC-12 / FR-094) */}
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <KeyRound className="h-4 w-4 text-indigo-600" />
              <h2 className="text-base font-bold text-slate-900">
                Human Approval Queue (POC-12 / FR-094)
              </h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              LangGraph <code className="rounded bg-slate-100 px-1">interrupt()</code> pause/resume
              gate bound to immutable SHA-256 payload hashes — supports V3 audited dry-run drafts
              and V4 governed Tier-3 GitHub issue execution (<code>FR-082</code> /{" "}
              <code>FR-094</code>).
            </p>
          </div>
          {canDecideApprovals && (
            <button
              type="button"
              onClick={() => setShowProposeForm((prev) => !prev)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700"
            >
              <Plus className="h-3.5 w-3.5" />
              {showProposeForm ? "Close Proposal Form" : "Propose Governed Action"}
            </button>
          )}
        </div>

        {canDecideApprovals && showProposeForm && (
          <form
            onSubmit={handleProposeSubmit}
            className="grid gap-3 rounded-lg border border-slate-200 bg-slate-50 p-4 sm:grid-cols-12"
          >
            <div className="sm:col-span-4">
              <label className="block text-xs font-medium text-slate-700">Action Type</label>
              <select
                value={actionType}
                onChange={(e) => setActionType(e.target.value as GovernanceActionType)}
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              >
                <option value="create_github_issue_draft">GitHub Issue Draft (Dry-Run)</option>
                <option value="create_github_issue">GitHub Issue (Live Tier 3)</option>
                <option value="create_jira_ticket_draft">Jira Ticket Draft (Dry-Run)</option>
                <option value="approve_roadmap_change">Approve Roadmap Change (Dry-Run)</option>
              </select>
            </div>
            <div className="sm:col-span-4">
              <label className="block text-xs font-medium text-slate-700">Title *</label>
              <input
                type="text"
                required
                minLength={3}
                value={actionTitle}
                onChange={(e) => setActionTitle(e.target.value)}
                placeholder="e.g. Queue async export engineering ticket"
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              />
            </div>
            <div className="sm:col-span-4">
              <label className="block text-xs font-medium text-slate-700">
                {actionType === "create_github_issue" ? "Issue Body *" : "Payload Summary"}
              </label>
              <input
                type="text"
                required={actionType === "create_github_issue"}
                value={actionNotes}
                onChange={(e) => setActionNotes(e.target.value)}
                placeholder={
                  actionType === "create_github_issue"
                    ? "Evidence-backed GitHub issue description"
                    : "Scope & justification"
                }
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
              />
            </div>
            {actionType === "create_github_issue" && (
              <>
                <div className="sm:col-span-6">
                  <label className="block text-xs font-medium text-slate-700">
                    Target Repo (allow-listed owner/repo) *
                  </label>
                  <input
                    type="text"
                    required
                    value={ghTargetRepo}
                    onChange={(e) => setGhTargetRepo(e.target.value)}
                    placeholder="e.g. owner/productpulse-v4-sandbox"
                    className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                  />
                </div>
                <div className="sm:col-span-6">
                  <label className="block text-xs font-medium text-slate-700">
                    Labels (comma-separated, optional)
                  </label>
                  <input
                    type="text"
                    value={ghLabels}
                    onChange={(e) => setGhLabels(e.target.value)}
                    placeholder="e.g. enterprise, productpulse"
                    className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                  />
                </div>
              </>
            )}
            <div className="flex justify-end sm:col-span-12">
              <button
                type="submit"
                disabled={proposeMutation.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
              >
                {proposeMutation.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                Create &amp; Pause for Approval
              </button>
            </div>
          </form>
        )}

        {approvalsQuery.isLoading ? (
          <div className="flex items-center text-xs text-slate-500">
            <Loader2 className="mr-2 h-3.5 w-3.5 animate-spin text-indigo-600" />
            Loading approval queue...
          </div>
        ) : (approvalsQuery.data?.items.length ?? 0) === 0 ? (
          <p className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500">
            No governed action proposals in this workspace yet.
          </p>
        ) : (
          <div className="space-y-3">
            {(approvalsQuery.data?.items ?? []).map((item) => (
              <div
                key={item.id}
                className="rounded-lg border border-slate-200 bg-slate-50/60 p-4 text-xs"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-slate-900">{item.title}</span>
                      <span className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                        {item.action_type} · v{item.action_version}
                      </span>
                      {item.action_type === "create_github_issue" && (
                        <span className="rounded-full border border-purple-200 bg-purple-50 px-2 py-0.5 text-[10px] font-semibold text-purple-800">
                          Tier 3 External Action
                        </span>
                      )}
                    </div>
                    <p
                      className="mt-1 font-mono text-[10px] text-slate-500"
                      title={item.payload_hash}
                    >
                      SHA-256: {item.payload_hash.slice(0, 16)}…
                    </p>
                  </div>
                  <span
                    className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold uppercase ${item.status === "executed"
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : item.status === "rejected" || item.status === "execution_failed"
                          ? "border-rose-200 bg-rose-50 text-rose-800"
                          : item.status === "executing"
                            ? "border-indigo-200 bg-indigo-50 text-indigo-800"
                            : item.status === "needs_reconciliation"
                              ? "border-orange-200 bg-orange-50 text-orange-800"
                              : item.status === "superseded"
                                ? "border-slate-300 bg-slate-100 text-slate-600"
                                : "border-amber-200 bg-amber-50 text-amber-800"
                      }`}
                  >
                    {item.status}
                  </span>
                </div>

                {(() => {
                  const fallbackUrl =
                    typeof item.execution_result_json?.issue_url === "string"
                      ? item.execution_result_json.issue_url
                      : null;
                  const candidateUrl = item.external_resource_url ?? fallbackUrl;
                  const safeUrl =
                    candidateUrl && candidateUrl.startsWith("https://") ? candidateUrl : null;
                  const fallbackId =
                    item.execution_result_json?.issue_number !== undefined &&
                    item.execution_result_json?.issue_number !== null
                      ? String(item.execution_result_json.issue_number)
                      : null;
                  const issueId = item.external_resource_id ?? fallbackId;
                  if (!safeUrl) {
                    return null;
                  }
                  return (
                    <p className="mt-2">
                      <a
                        href={safeUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 font-semibold text-indigo-700 underline hover:text-indigo-900"
                      >
                        GitHub Issue #{issueId ?? "created"} ↗
                      </a>
                    </p>
                  );
                })()}

                {item.execution_error && (
                  <p className="mt-2 rounded border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-[11px] text-rose-800">
                    <span className="font-semibold">Execution Error:</span> {item.execution_error}
                  </p>
                )}

                {item.decision_rationale && (
                  <p className="mt-2 text-slate-600">
                    <span className="font-semibold">Rationale:</span> {item.decision_rationale}
                  </p>
                )}

                {item.status === "pending" && canDecideApprovals && (
                  <div className="mt-3 space-y-2 border-t border-slate-200 pt-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        value={rationaleById[item.id] ?? ""}
                        onChange={(e) =>
                          setRationaleById((prev) => ({ ...prev, [item.id]: e.target.value }))
                        }
                        placeholder="Decision rationale (optional)"
                        className="min-w-[200px] flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                      />
                      <button
                        type="button"
                        disabled={decideMutation.isPending}
                        onClick={() =>
                          decideMutation.mutate({
                            approvalId: item.id,
                            decision: "approve",
                            payloadHash: item.payload_hash,
                            rationale: rationaleById[item.id] ?? "",
                          })
                        }
                        className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-60"
                      >
                        Approve &amp; Resume
                      </button>
                      <button
                        type="button"
                        disabled={decideMutation.isPending}
                        onClick={() =>
                          decideMutation.mutate({
                            approvalId: item.id,
                            decision: "reject",
                            payloadHash: item.payload_hash,
                            rationale: rationaleById[item.id] ?? "",
                          })
                        }
                        className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-60"
                      >
                        Reject
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          if (editingApprovalId === item.id) {
                            setEditingApprovalId(null);
                          } else {
                            setEditingApprovalId(item.id);
                            setEditTitle(item.title);
                            setEditNotes(String(item.payload_json?.summary ?? ""));
                            setEditRationale("");
                          }
                        }}
                        className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"
                      >
                        {editingApprovalId === item.id ? "Cancel Edit" : "Edit & New Version"}
                      </button>
                    </div>

                    {editingApprovalId === item.id && (
                      <div className="grid gap-2 rounded-lg border border-indigo-200 bg-white p-3 sm:grid-cols-12">
                        <div className="sm:col-span-4">
                          <label className="block text-[11px] font-medium text-slate-700">
                            Revised Title
                          </label>
                          <input
                            type="text"
                            value={editTitle}
                            onChange={(e) => setEditTitle(e.target.value)}
                            className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-xs"
                          />
                        </div>
                        <div className="sm:col-span-4">
                          <label className="block text-[11px] font-medium text-slate-700">
                            Revised Payload Summary
                          </label>
                          <input
                            type="text"
                            value={editNotes}
                            onChange={(e) => setEditNotes(e.target.value)}
                            className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-xs"
                          />
                        </div>
                        <div className="sm:col-span-4">
                          <label className="block text-[11px] font-medium text-slate-700">
                            Revision Rationale
                          </label>
                          <input
                            type="text"
                            value={editRationale}
                            onChange={(e) => setEditRationale(e.target.value)}
                            placeholder="Why supersede v1?"
                            className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-xs"
                          />
                        </div>
                        <div className="flex justify-end sm:col-span-12">
                          <button
                            type="button"
                            disabled={editApprovalMutation.isPending}
                            onClick={() =>
                              editApprovalMutation.mutate({
                                approvalId: item.id,
                                title: editTitle,
                                notes: editNotes,
                                rationale: editRationale,
                                basePayload: item.payload_json ?? {},
                              })
                            }
                            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                          >
                            {editApprovalMutation.isPending && (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            )}
                            Supersede v{item.action_version} &amp; Create v{item.action_version + 1}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
