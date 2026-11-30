"use client";

import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import {
  fetchInvestigationEvents,
  streamV0Investigation,
  type EvidenceItem,
  type ExecutionMode,
  type InvestigationRoute,
  type StreamEventFrame,
  type V0InvestigationResponse,
} from "@/lib/api";

const SAMPLE_PROMPTS: readonly string[] = [
  "Why has enterprise customer churn increased?",
  "What performance or timeout issues are enterprise accounts reporting?",
  "Are customers experiencing slow CSV or PDF exports?",
];

function formatRouteLabel(route: InvestigationRoute): string {
  if (route === "analytics_only") {
    return "Supervisor -> Analytics Only";
  }
  if (route === "feedback_only") {
    return "Supervisor -> Feedback Only";
  }
  return "Supervisor -> Feedback + Analytics (Parallel)";
}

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

export default function WorkspaceInvestigationsPage() {
  const { accessToken } = useAuth();
  const { workspaceId, workspace } = useWorkspace();

  const [queryInput, setQueryInput] = useState<string>(SAMPLE_PROMPTS[0]);
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("multi_agent");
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
        executionMode,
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

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = queryInput.trim();
    if (trimmed.length < 3 || !accessToken || isStreaming) {
      return;
    }
    void handleStartStream(trimmed);
  }

  return (
    <div className="space-y-5 rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-slate-900">AI Investigations Workbench</h1>
          <p className="text-sm text-slate-500">
            Streaming LangGraph investigation scoped strictly to{" "}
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
        <div className="rounded-lg border border-dashed border-slate-200 bg-slate-50 p-6 text-center text-sm text-slate-500">
          Submit a question above to stream live progress and inspect grounded SQL metrics + Hybrid
          RAG citations.
        </div>
      )}

      {streamResult && (
        <div className="space-y-6 pt-2">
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
                  {streamResult.validation_passed ? "Validated" : "Validated with warnings"}
                </span>
              </div>
              <span className="font-mono text-[11px] text-slate-500">
                thread: {streamResult.thread_id}
              </span>
            </div>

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
              </div>
            )}

            <div>
              <h2 className="text-sm font-semibold text-slate-900">Executive Summary</h2>
              <p className="mt-1 text-sm leading-relaxed text-slate-700">
                {streamResult.synthesis.executive_summary}
              </p>
            </div>

            <div className="grid gap-4 md:grid-cols-3">
              <div className="rounded-lg border border-slate-200 bg-white p-3.5">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Key Findings
                </h3>
                <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs text-slate-700">
                  {streamResult.synthesis.key_findings.map((finding) => (
                    <li key={finding}>{finding}</li>
                  ))}
                </ul>
              </div>
              <div className="rounded-lg border border-slate-200 bg-white p-3.5">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Hypotheses (Non-Causal)
                </h3>
                <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs text-slate-700">
                  {streamResult.synthesis.hypotheses.map((hyp) => (
                    <li key={hyp}>{hyp}</li>
                  ))}
                </ul>
              </div>
              <div className="rounded-lg border border-slate-200 bg-white p-3.5">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Recommended Actions
                </h3>
                <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs text-slate-700">
                  {streamResult.synthesis.recommended_actions.map((action) => (
                    <li key={action}>{action}</li>
                  ))}
                </ul>
              </div>
            </div>
          </div>

          <div className="space-y-3">
            <h2 className="text-sm font-semibold text-slate-900">
              Quantitative Evidence (Governed SQL)
            </h2>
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
                      <td className="px-3.5 py-2.5 font-medium text-slate-900">{item.metric}</td>
                      <td className="px-3.5 py-2.5 font-semibold text-indigo-700">
                        {formatMetricValue(item)}
                      </td>
                      <td className="px-3.5 py-2.5 text-slate-600">{item.period ?? "—"}</td>
                      <td className="px-3.5 py-2.5 text-slate-600">{item.segment ?? "all"}</td>
                      <td className="px-3.5 py-2.5 font-mono text-[11px] text-slate-500">
                        {item.source_ref}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="space-y-3">
            <h2 className="text-sm font-semibold text-slate-900">
              Qualitative Customer Feedback Evidence (Hybrid RAG)
            </h2>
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
                    <h3 className="mt-2 text-sm font-semibold text-slate-900">{hit.subject}</h3>
                    <p className="mt-1.5 text-xs leading-relaxed text-slate-600">{hit.excerpt}</p>
                  </div>
                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-2 text-[11px] text-slate-500">
                    <span className="font-mono">{hit.source_ref}</span>
                    <span>provenance: {hit.provenance}</span>
                  </div>
                </article>
              ))}
            </div>
          </div>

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
    </div>
  );
}
