"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  History,
  Loader2,
  MessageSquarePlus,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import {
  EvidenceInspectorDrawer,
  type InspectedEvidence,
} from "@/components/evidence-inspector-drawer";
import { useWorkspace } from "@/components/workspace-shell";
import {
  fetchInvestigationDetail,
  fetchInvestigationEvents,
  fetchInvestigationHistory,
  streamV0Investigation,
  type EvidenceItem,
  type ExecutionMode,
  type InvestigationRoute,
  type RetrievedEvidence,
  type StreamEventFrame,
  type V0InvestigationResponse,
} from "@/lib/api";

const SAMPLE_PROMPTS: readonly string[] = [
  "Why has enterprise customer churn increased?",
  "What performance or timeout issues are enterprise accounts reporting?",
  "Are customers experiencing slow CSV or PDF exports?",
];

function formatRouteLabel(route: InvestigationRoute): string {
  if (route === "analytics_only") return "Supervisor -> Analytics Only";
  if (route === "feedback_only") return "Supervisor -> Feedback Only";
  return "Supervisor -> Feedback + Analytics (Parallel)";
}

function formatMetricValue(item: EvidenceItem): string {
  if (item.unit === "percent") return `${item.value.toFixed(2)}%`;
  if (item.unit === "usd") {
    return `$${item.value.toLocaleString("en-US", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })}`;
  }
  return item.value.toLocaleString("en-US");
}

function statusBadge(status: string) {
  const s = status.toUpperCase();
  if (s === "COMPLETED") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
        <CheckCircle2 className="h-3 w-3" /> COMPLETED
      </span>
    );
  }
  if (s === "PARTIAL") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-700">
        <AlertTriangle className="h-3 w-3" /> PARTIAL
      </span>
    );
  }
  if (s === "RUNNING") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-[10px] font-semibold text-sky-700">
        <Loader2 className="h-3 w-3 animate-spin" /> RUNNING
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-[10px] font-semibold text-rose-700">
      <AlertTriangle className="h-3 w-3" /> FAILED
    </span>
  );
}

function formatShortTime(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function resolveEvidenceById(
  evidenceId: string,
  result: V0InvestigationResponse | null,
): InspectedEvidence {
  if (!result) return { kind: "unknown", evidenceId };
  const metricMatch = result.metrics_evidence.find(
    (m) => m.evidence_id === evidenceId || m.source_ref === evidenceId,
  );
  if (metricMatch) return { kind: "analytics", item: metricMatch };

  const fbMatch = result.feedback_evidence.find(
    (f) =>
      f.ticket_id === evidenceId ||
      `ev_ticket_${f.ticket_id}` === evidenceId ||
      f.source_ref === evidenceId,
  );
  if (fbMatch) return { kind: "feedback", item: fbMatch };

  return { kind: "unknown", evidenceId };
}

export default function WorkspaceInvestigationsPage() {
  const { accessToken } = useAuth();
  const { workspaceId, workspace } = useWorkspace();
  const queryClient = useQueryClient();

  const [queryInput, setQueryInput] = useState<string>(SAMPLE_PROMPTS[0]);
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("multi_agent");
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [timelineEvents, setTimelineEvents] = useState<StreamEventFrame[]>([]);
  const [activeInvestigationId, setActiveInvestigationId] = useState<string | null>(null);
  const [lastSequence, setLastSequence] = useState<number>(0);
  const [streamResult, setStreamResult] = useState<V0InvestigationResponse | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [isReplaying, setIsReplaying] = useState<boolean>(false);
  const [inspectedEvidence, setInspectedEvidence] = useState<InspectedEvidence | null>(null);

  // Support deep-link /workspace/[id]/investigations?runId=<uuid> from Overview
  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const runIdParam = params.get("runId");
    if (runIdParam) {
      setSelectedRunId(runIdParam);
    }
  }, [workspaceId]);

  const historyQuery = useQuery({
    queryKey: ["investigations", workspaceId],
    queryFn: ({ signal }) =>
      fetchInvestigationHistory(workspaceId, { limit: 25, offset: 0 }, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const detailQuery = useQuery({
    queryKey: ["investigation-detail", workspaceId, selectedRunId],
    queryFn: ({ signal }) =>
      fetchInvestigationDetail(workspaceId, selectedRunId!, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId && selectedRunId && !isStreaming),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const historicalDetail = selectedRunId && !isStreaming ? detailQuery.data ?? null : null;
  const activeResult: V0InvestigationResponse | null = isStreaming
    ? streamResult
    : historicalDetail?.result_payload ?? streamResult;
  const activeStatus = isStreaming
    ? "RUNNING"
    : historicalDetail?.status ?? activeResult?.outcome ?? null;
  const activeEvents: StreamEventFrame[] = isStreaming
    ? timelineEvents
    : historicalDetail
      ? historicalDetail.events.map((ev) => ({
        sequence: ev.sequence,
        eventType: ev.event_type,
        payload: ev.event_payload,
      }))
      : timelineEvents;

  async function handleStartStream(question: string) {
    setSelectedRunId(null);
    setIsStreaming(true);
    setStreamError(null);
    setStreamResult(null);
    setTimelineEvents([]);
    setActiveInvestigationId(null);
    setLastSequence(0);

    let capturedRunId: string | null = null;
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
            capturedRunId = invId;
            setActiveInvestigationId(invId);
          }
        },
        6,
        executionMode,
      );
      if (result) {
        setStreamResult(result);
      }
      if (capturedRunId) {
        setSelectedRunId(capturedRunId);
      }
    } catch (err) {
      setStreamError(err instanceof Error ? err.message : "Investigation stream interrupted.");
    } finally {
      setIsStreaming(false);
      void queryClient.invalidateQueries({ queryKey: ["investigations", workspaceId] });
    }
  }

  async function handleReplayEvents() {
    if (!activeInvestigationId || !accessToken) return;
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
      void queryClient.invalidateQueries({ queryKey: ["investigations", workspaceId] });
    } catch (err) {
      setStreamError(err instanceof Error ? err.message : "Event replay failed.");
    } finally {
      setIsReplaying(false);
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = queryInput.trim();
    if (trimmed.length < 3 || !accessToken || isStreaming) return;
    void handleStartStream(trimmed);
  }

  function handleAskFollowUp() {
    if (!activeResult) return;
    const topic = activeResult.query.replace(/\?+$/, "");
    const firstFinding = activeResult.synthesis.key_findings[0];
    const prompt = firstFinding
      ? `Follow-up on "${topic}": What specific customer feedback or actions address "${firstFinding.slice(0, 100)}"?`
      : `Follow-up on "${topic}": Which segments or recurring issues warrant immediate investigation?`;
    setQueryInput(prompt.slice(0, 480));
    const el = document.getElementById("v1-query-input");
    el?.focus();
  }

  const historyItems = historyQuery.data?.items ?? [];

  return (
    <div className="grid gap-5 lg:grid-cols-12">
      {/* Persistent Investigation History Rail */}
      <aside className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs lg:col-span-4 xl:col-span-3">
        <div className="flex items-center justify-between gap-2 border-b border-slate-100 pb-3">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-indigo-600" />
            <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-800">
              History ({historyItems.length})
            </h2>
          </div>
          <button
            type="button"
            onClick={() => void historyQuery.refetch()}
            className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            title="Refresh history"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
        </div>

        {historyQuery.isLoading ? (
          <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading runs...
          </div>
        ) : historyItems.length === 0 ? (
          <p className="py-6 text-center text-xs text-slate-500">
            No persisted investigations yet for this workspace. Run your first query to build
            auditable history.
          </p>
        ) : (
          <ul className="mt-3 max-h-[640px] space-y-2 overflow-y-auto pr-1">
            {historyItems.map((run) => {
              const isSelected = selectedRunId === run.id && !isStreaming;
              return (
                <li key={run.id}>
                  <button
                    type="button"
                    disabled={isStreaming}
                    onClick={() => {
                      setStreamError(null);
                      setSelectedRunId(run.id);
                    }}
                    className={`w-full rounded-lg border p-2.5 text-left transition ${isSelected
                      ? "border-indigo-500 bg-indigo-50/60"
                      : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50"
                      }`}
                  >
                    <p className="line-clamp-2 text-xs font-semibold text-slate-900">{run.query}</p>
                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                      {statusBadge(run.status)}
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                        {run.execution_mode}
                      </span>
                    </div>
                    <div className="mt-1.5 flex items-center justify-between text-[10px] text-slate-400">
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3 w-3" />
                        {formatShortTime(run.created_at)}
                      </span>
                      {run.total_latency_ms !== null && (
                        <span>{(run.total_latency_ms / 1000).toFixed(1)}s</span>
                      )}
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </aside>

      {/* Main Investigation Workbench */}
      <div className="space-y-5 rounded-xl border border-slate-200 bg-white p-6 shadow-xs lg:col-span-8 xl:col-span-9">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold text-slate-900">AI Investigations Workbench</h1>
            <p className="text-sm text-slate-500">
              Evidence-backed LangGraph investigations scoped strictly to{" "}
              <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
            </p>
          </div>

          <div className="flex items-center gap-2">
            <label htmlFor="exec-mode-select" className="text-xs font-medium text-slate-600">
              Mode:
            </label>
            <select
              id="exec-mode-select"
              value={executionMode}
              onChange={(e) => setExecutionMode(e.target.value as ExecutionMode)}
              disabled={isStreaming}
              className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-800 focus:border-indigo-500 focus:outline-none"
            >
              <option value="multi_agent">Multi-Agent (Parallel Specialists)</option>
              <option value="single_agent">Single-Agent (V1 Baseline)</option>
            </select>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3">
          <div className="flex flex-col gap-2 sm:flex-row">
            <label htmlFor="v1-query-input" className="sr-only">
              Investigation question
            </label>
            <input
              id="v1-query-input"
              type="text"
              value={queryInput}
              onChange={(e) => setQueryInput(e.target.value)}
              placeholder="Ask a product intelligence question..."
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
              {isStreaming ? "Streaming..." : "Run Investigation"}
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

        {/* Historical detail loader */}
        {detailQuery.isLoading && selectedRunId && !isStreaming && (
          <div className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-4 text-xs text-slate-600">
            <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
            Loading persisted investigation run...
          </div>
        )}

        {/* Execution Timeline (Live SSE or Historical run_events) */}
        {activeEvents.length > 0 && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                {isStreaming ? "Live Execution Timeline (SSE)" : "Persisted Execution Timeline"}
              </p>
              <span className="font-mono text-[11px] text-slate-500">
                {activeEvents.length} event(s)
              </span>
            </div>
            <ol className="mt-2.5 flex flex-wrap items-center gap-2">
              {activeEvents.map((ev) => {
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

        {/* Stream Error + Replay Recovery */}
        {streamError && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800">
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span>{streamError}</span>
            </div>
            {activeInvestigationId && (
              <button
                type="button"
                onClick={() => void handleReplayEvents()}
                disabled={isReplaying}
                className="inline-flex items-center gap-1.5 rounded-md border border-rose-300 bg-white px-3 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-60"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${isReplaying ? "animate-spin" : ""}`} />
                Reconnect / Replay Events
              </button>
            )}
          </div>
        )}

        {/* Honest FAILED / PARTIAL Banner */}
        {activeStatus === "FAILED" && !isStreaming && (
          <div className="flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 p-4 text-xs text-rose-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
            <div>
              <p className="font-semibold">Investigation Run Failed</p>
              <p className="mt-0.5">
                This persisted run ended with status <strong>FAILED</strong> and produced no
                validated synthesis. Retry the query or inspect the execution timeline above.
              </p>
            </div>
          </div>
        )}

        {activeStatus === "PARTIAL" && !isStreaming && (
          <div className="flex items-start gap-2.5 rounded-lg border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <div>
              <p className="font-semibold">Partial Validation Outcome</p>
              <p className="mt-0.5">
                This run stopped under bounded HLG-03 caps (
                <code>{activeResult?.execution_trace?.loop_exit_reason ?? "partial"}</code>). Review
                warnings and inspect individual evidence items before acting.
              </p>
            </div>
          </div>
        )}

        {/* Validated Synthesis + Trace + Clickable Evidence */}
        {activeResult && (
          <div className="space-y-5 border-t border-slate-200 pt-5">
            {/* Execution Trace Strip + Ask Follow-Up */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-4 py-2.5 text-xs text-slate-700">
              <div className="flex flex-wrap items-center gap-2">
                {statusBadge(activeResult.outcome ?? activeResult.status)}
                <span className="font-semibold text-slate-900">
                  {formatRouteLabel(activeResult.route)}
                </span>
                {activeResult.execution_trace && (
                  <>
                    <span className="text-slate-400">·</span>
                    <span>
                      Mode: <strong>{activeResult.execution_trace.execution_mode ?? "multi_agent"}</strong>
                    </span>
                    <span className="text-slate-400">·</span>
                    <span>
                      Exit: <code>{activeResult.execution_trace.loop_exit_reason ?? "passed"}</code>
                    </span>
                    <span className="text-slate-400">·</span>
                    <span>
                      LLM calls: <strong>{activeResult.execution_trace.llm_calls.count}</strong>{" "}
                      (retries: {activeResult.execution_trace.synthesis_retries ?? 0})
                    </span>
                    <span className="text-slate-400">·</span>
                    <span>
                      Latency:{" "}
                      <strong>
                        {(activeResult.execution_trace.total_latency_ms / 1000).toFixed(2)}s
                      </strong>
                    </span>
                    {(activeResult.execution_trace.frozen_nodes_reused?.length ?? 0) > 0 && (
                      <>
                        <span className="text-slate-400">·</span>
                        <span>
                          Frozen reused:{" "}
                          <code>
                            {(activeResult.execution_trace.frozen_nodes_reused ?? []).join(", ")}
                          </code>
                        </span>
                      </>
                    )}
                  </>
                )}
              </div>

              {((activeResult.outcome ?? activeResult.status) === "COMPLETED" ||
                (activeResult.outcome ?? activeResult.status) === "PARTIAL") && (
                  <button
                    type="button"
                    onClick={handleAskFollowUp}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"
                  >
                    <MessageSquarePlus className="h-3.5 w-3.5" />
                    Ask Follow-Up
                  </button>
                )}
            </div>

            {/* Synthesis Card */}
            <div className="rounded-xl border border-indigo-100 bg-indigo-50/40 p-5">
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-indigo-600" />
                <h2 className="text-sm font-semibold text-slate-900">Executive Summary</h2>
                {activeResult.validation_passed && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                    <ShieldCheck className="h-3 w-3" /> Grounded
                  </span>
                )}
              </div>
              <p className="mt-2 text-sm leading-relaxed text-slate-800">
                {activeResult.synthesis.executive_summary}
              </p>

              {/* Clickable Cited Evidence Badges */}
              {activeResult.synthesis.cited_evidence_ids.length > 0 && (
                <div className="mt-3 flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] font-semibold text-slate-500">
                    Citations (click to inspect):
                  </span>
                  {activeResult.synthesis.cited_evidence_ids.map((evId) => (
                    <button
                      key={evId}
                      type="button"
                      onClick={() =>
                        setInspectedEvidence(resolveEvidenceById(evId, activeResult))
                      }
                      className="rounded-md border border-indigo-200 bg-white px-2 py-0.5 font-mono text-[11px] font-medium text-indigo-700 transition hover:border-indigo-400 hover:bg-indigo-50"
                    >
                      {evId}
                    </button>
                  ))}
                </div>
              )}

              <div className="mt-4 grid gap-4 md:grid-cols-3">
                <div>
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Key Findings
                  </h3>
                  <ul className="mt-1.5 space-y-1 text-xs text-slate-700">
                    {activeResult.synthesis.key_findings.map((f, i) => (
                      <li key={`kf-${i}`}>• {f}</li>
                    ))}
                  </ul>
                </div>
                <div>
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Hypotheses (Non-Causal)
                  </h3>
                  <ul className="mt-1.5 space-y-1 text-xs text-slate-700">
                    {activeResult.synthesis.hypotheses.map((h, i) => (
                      <li key={`hy-${i}`}>• {h}</li>
                    ))}
                  </ul>
                </div>
                <div>
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Recommended Actions
                  </h3>
                  <ul className="mt-1.5 space-y-1 text-xs text-slate-700">
                    {activeResult.synthesis.recommended_actions.map((a, i) => (
                      <li key={`ra-${i}`}>• {a}</li>
                    ))}
                  </ul>
                </div>
              </div>
            </div>

            {/* Clickable Quantitative & Qualitative Evidence Grids */}
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="rounded-xl border border-slate-200 p-4">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Quantitative SQL Evidence ({activeResult.metrics_evidence.length})
                </h3>
                <div className="mt-2.5 space-y-2">
                  {activeResult.metrics_evidence.map((m) => (
                    <button
                      key={m.evidence_id}
                      type="button"
                      onClick={() => setInspectedEvidence({ kind: "analytics", item: m })}
                      className="flex w-full items-center justify-between rounded-lg border border-slate-100 bg-slate-50/70 px-3 py-2 text-left text-xs transition hover:border-indigo-300 hover:bg-indigo-50/40"
                    >
                      <div className="min-w-0">
                        <p className="font-medium text-slate-900">{m.metric}</p>
                        <p className="truncate font-mono text-[10px] text-slate-400">
                          {m.evidence_id} · {m.period ?? "all"} · {m.segment ?? "all"}
                        </p>
                      </div>
                      <span className="shrink-0 font-bold text-slate-900">
                        {formatMetricValue(m)}
                      </span>
                    </button>
                  ))}
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 p-4">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Qualitative Feedback Evidence ({activeResult.feedback_evidence.length})
                </h3>
                <div className="mt-2.5 space-y-2">
                  {activeResult.feedback_evidence.map((fb: RetrievedEvidence) => (
                    <button
                      key={fb.ticket_id}
                      type="button"
                      onClick={() => setInspectedEvidence({ kind: "feedback", item: fb })}
                      className="block w-full rounded-lg border border-slate-100 bg-slate-50/70 px-3 py-2 text-left text-xs transition hover:border-emerald-300 hover:bg-emerald-50/40"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <p className="truncate font-medium text-slate-900">{fb.subject}</p>
                        <span className="shrink-0 font-mono text-[10px] text-slate-400">
                          RRF {fb.rrf_score.toFixed(3)}
                        </span>
                      </div>
                      <p className="mt-1 line-clamp-2 text-[11px] text-slate-600">{fb.excerpt}</p>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Clickable Evidence Inspector Slide-Over Drawer */}
      <EvidenceInspectorDrawer
        evidence={inspectedEvidence}
        onClose={() => setInspectedEvidence(null)}
      />
    </div>
  );
}
