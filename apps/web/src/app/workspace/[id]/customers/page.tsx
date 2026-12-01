"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Database,
  ExternalLink,
  Info,
  Loader2,
  MessageSquareText,
  RotateCcw,
  Search,
  Sparkles,
  Users,
} from "lucide-react";
import Link from "next/link";
import { useAuth } from "@/components/auth-provider";
import { CustomerIntelligencePanels } from "@/components/customer-intelligence-panels";
import { useWorkspace } from "@/components/workspace-shell";
import {
  type DataProvenance,
  type FeedbackFilters,
  fetchWorkspaceFeedback,
  fetchWorkspaceFeedbackThemes,
} from "@/lib/api";

const PAGE_SIZE = 20;

function formatLabel(raw: string): string {
  if (raw === "unavailable") return "Unavailable";
  if (raw === "unclassified") return "Unclassified";
  return raw
    .split("_")
    .map((part) => (part.length > 0 ? part[0].toUpperCase() + part.slice(1) : ""))
    .join(" ");
}

function provenanceBadge(provenance: DataProvenance) {
  if (provenance === "real_world") {
    return (
      <span className="inline-flex items-center rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
        Real-World
      </span>
    );
  }
  if (provenance === "customer_uploaded") {
    return (
      <span className="inline-flex items-center rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700">
        Customer Uploaded
      </span>
    );
  }
  return (
    <span className="inline-flex items-center rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700">
      Synthetic
    </span>
  );
}

function sentimentBadge(sentiment: string) {
  const s = sentiment.toLowerCase();
  if (s === "positive") {
    return (
      <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
        Positive
      </span>
    );
  }
  if (s === "negative") {
    return (
      <span className="rounded-full bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700">
        Negative
      </span>
    );
  }
  if (s === "neutral") {
    return (
      <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700">
        Neutral
      </span>
    );
  }
  return (
    <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-500">
      Unclassified
    </span>
  );
}

function formatDate(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

export default function WorkspaceCustomersPage() {
  const { accessToken } = useAuth();
  const { workspace, workspaceId } = useWorkspace();

  const [searchInput, setSearchInput] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [category, setCategory] = useState("");
  const [sentiment, setSentiment] = useState("");
  const [segment, setSegment] = useState("");
  const [provenance, setProvenance] = useState("");
  const [offset, setOffset] = useState(0);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const filters: FeedbackFilters = {
    q: appliedQuery || undefined,
    category: category || undefined,
    sentiment: sentiment || undefined,
    segment: segment || undefined,
    provenance: provenance || undefined,
    limit: PAGE_SIZE,
    offset,
  };

  const themesQuery = useQuery({
    queryKey: ["feedback-themes", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceFeedbackThemes(workspaceId, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const feedbackQuery = useQuery({
    queryKey: ["feedback", workspaceId, filters],
    queryFn: ({ signal }) => fetchWorkspaceFeedback(workspaceId, filters, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const themes = themesQuery.data;
  const feedback = feedbackQuery.data;
  const hasAnyFilters = Boolean(appliedQuery || category || sentiment || segment || provenance);

  function resetFilters() {
    setSearchInput("");
    setAppliedQuery("");
    setCategory("");
    setSentiment("");
    setSegment("");
    setProvenance("");
    setOffset(0);
  }

  function applyCategoryFilter(nextCat: string) {
    setCategory((prev) => (prev === nextCat ? "" : nextCat));
    setOffset(0);
  }

  function applySentimentFilter(nextSent: string) {
    setSentiment((prev) => (prev === nextSent ? "" : nextSent));
    setOffset(0);
  }

  function applySegmentFilter(nextSeg: string) {
    setSegment((prev) => (prev === nextSeg ? "" : nextSeg));
    setOffset(0);
  }

  const isEmptyWorkspace = themes !== undefined && themes.total_records === 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Customer Intelligence</h1>
          <p className="text-sm text-slate-500">
            Deterministic feedback explorer and SQL breakdowns for{" "}
            <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
          </p>
        </div>
        <Link
          href={`/workspace/${workspaceId}/sources`}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <Database className="h-3.5 w-3.5" />
          Manage Data Sources
        </Link>
      </div>

      {themesQuery.isLoading && (
        <div className="flex items-center gap-2.5 rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-600">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
          Loading customer intelligence aggregates...
        </div>
      )}

      {themesQuery.isError && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-800">
          <p className="font-semibold">Unable to load customer intelligence</p>
          <p className="mt-1 text-xs">{themesQuery.error.message}</p>
        </div>
      )}

      {isEmptyWorkspace && (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <MessageSquareText className="mx-auto h-8 w-8 text-slate-400" />
          <p className="mt-3 text-sm font-semibold text-slate-900">
            No customer feedback records ingested yet
          </p>
          <p className="mt-1 text-xs text-slate-500">
            Upload a customer feedback CSV or sync public GitHub issues (e.g.,{" "}
            <code>PostHog/posthog</code>) to explore themes, sentiment, and segment breakdowns.
          </p>
          <div className="mt-4">
            <Link
              href={`/workspace/${workspaceId}/sources`}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
            >
              <Database className="h-3.5 w-3.5" />
              Go to Data Sources
            </Link>
          </div>
        </div>
      )}

      {themes && themes.total_records > 0 && (
        <>
          {/* Summary & Distribution Strip */}
          <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-slate-500">
                <span>Total Feedback Records</span>
                <MessageSquareText className="h-4 w-4 text-indigo-600" />
              </div>
              <p className="mt-2 text-2xl font-bold text-slate-900">{themes.total_records}</p>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {themes.by_provenance.map((b) => (
                  <span
                    key={b.label}
                    className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600"
                  >
                    {formatLabel(b.label)}: {b.record_count}
                  </span>
                ))}
              </div>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-slate-500">
                <span>Unique Customers Affected</span>
                <Users className="h-4 w-4 text-emerald-600" />
              </div>
              <p className="mt-2 text-2xl font-bold text-slate-900">
                {themes.distinct_customers}
              </p>
              <p className="mt-1.5 text-[11px] text-slate-500">
                {themes.records_without_customer_id > 0
                  ? `${themes.records_without_customer_id} record(s) have no account ID (GitHub / CSV)`
                  : "All records linked to a customer account ID"}
              </p>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                Sentiment Breakdown
              </p>
              <div className="mt-2.5 flex flex-wrap gap-1.5">
                {themes.by_sentiment.map((b) => {
                  const active = sentiment === b.label;
                  return (
                    <button
                      key={b.label}
                      type="button"
                      onClick={() => applySentimentFilter(b.label)}
                      className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition ${
                        active
                          ? "border-indigo-600 bg-indigo-600 text-white"
                          : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
                      }`}
                    >
                      {formatLabel(b.label)} ({b.record_count})
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                Segment Breakdown
              </p>
              <div className="mt-2.5 flex flex-wrap gap-1.5">
                {themes.by_segment.map((b) => {
                  const active = segment === b.label;
                  const isUnavailable = b.label === "unavailable";
                  return (
                    <button
                      key={b.label}
                      type="button"
                      onClick={() => applySegmentFilter(b.label)}
                      className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition ${
                        active
                          ? "border-indigo-600 bg-indigo-600 text-white"
                          : isUnavailable
                            ? "border-dashed border-slate-300 bg-slate-50 text-slate-500 hover:bg-slate-100"
                            : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
                      }`}
                    >
                      {formatLabel(b.label)} ({b.record_count})
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* V3-S4: Semantic Clusters, Period Trends, and JTBD Insights */}
          <CustomerIntelligencePanels
            workspaceId={workspaceId}
            accessToken={accessToken ?? ""}
            role={workspace?.role ?? "viewer"}
          />

          {/* Clickable Category Pills */}
          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                Feedback Categories (click to filter)
              </p>
              <span className="text-[11px] text-slate-400">
                Showing record count · distinct accounts
              </span>
            </div>
            <div className="mt-2.5 flex flex-wrap gap-2">
              {themes.by_category.map((b) => {
                const active = category === b.label;
                return (
                  <button
                    key={b.label}
                    type="button"
                    onClick={() => applyCategoryFilter(b.label)}
                    className={`rounded-lg border px-3 py-1 text-xs font-medium transition ${
                      active
                        ? "border-indigo-600 bg-indigo-600 text-white"
                        : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
                    }`}
                  >
                    {formatLabel(b.label)}{" "}
                    <span className={active ? "text-indigo-100" : "text-slate-500"}>
                      ({b.record_count} rec · {b.distinct_customer_count} acct)
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Governance / Methodology Notice */}
          <div className="flex items-start gap-2.5 rounded-xl border border-sky-200 bg-sky-50/70 px-4 py-3 text-xs text-sky-900">
            <Info className="mt-0.5 h-4 w-4 shrink-0 text-sky-600" />
            <div>
              <span className="font-semibold">Methodology & Governance:</span> All counts above are
              computed from validated read-only SQL database aggregates (not RAG top-K samples) at
              $0 LLM cost. Record counts are distinguished from unique customer accounts, and
              feedback volume alone does not establish churn causation.
            </div>
          </div>

          {/* Top Feature Requests Strip */}
          {themes.top_feature_requests.length > 0 && (
            <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-indigo-600" />
                <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
                  Recent Feature Requests ({themes.top_feature_requests.length})
                </h2>
              </div>
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                {themes.top_feature_requests.slice(0, 4).map((item) => (
                  <div
                    key={item.id}
                    className="flex items-start justify-between gap-2 rounded-lg border border-slate-100 bg-slate-50/70 p-2.5 text-xs"
                  >
                    <div className="min-w-0">
                      <p className="truncate font-medium text-slate-900">{item.subject}</p>
                      <p className="mt-0.5 font-mono text-[10px] text-slate-400">
                        {item.source_ref}
                      </p>
                    </div>
                    {item.source_url && (
                      <a
                        href={item.source_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="shrink-0 text-indigo-600 hover:text-indigo-800"
                        title="Open external source"
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                      </a>
                    )}
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* Search & Multi-Filter Bar */}
          <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <form
              className="grid gap-3 md:grid-cols-6"
              onSubmit={(e) => {
                e.preventDefault();
                setAppliedQuery(searchInput.trim());
                setOffset(0);
              }}
            >
              <div className="relative md:col-span-2">
                <Search className="pointer-events-none absolute top-2.5 left-3 h-4 w-4 text-slate-400" />
                <input
                  type="text"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder="Search keywords or issue #..."
                  className="w-full rounded-lg border border-slate-300 py-1.5 pr-3 pl-9 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <select
                value={category}
                onChange={(e) => {
                  setCategory(e.target.value);
                  setOffset(0);
                }}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">All Categories</option>
                {themes.by_category.map((b) => (
                  <option key={b.label} value={b.label}>
                    {formatLabel(b.label)} ({b.record_count})
                  </option>
                ))}
              </select>

              <select
                value={sentiment}
                onChange={(e) => {
                  setSentiment(e.target.value);
                  setOffset(0);
                }}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">All Sentiments</option>
                {themes.by_sentiment.map((b) => (
                  <option key={b.label} value={b.label}>
                    {formatLabel(b.label)} ({b.record_count})
                  </option>
                ))}
              </select>

              <select
                value={segment}
                onChange={(e) => {
                  setSegment(e.target.value);
                  setOffset(0);
                }}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">All Segments</option>
                {themes.by_segment.map((b) => (
                  <option key={b.label} value={b.label}>
                    {formatLabel(b.label)} ({b.record_count})
                  </option>
                ))}
              </select>

              <select
                value={provenance}
                onChange={(e) => {
                  setProvenance(e.target.value);
                  setOffset(0);
                }}
                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">All Provenance</option>
                {themes.by_provenance.map((b) => (
                  <option key={b.label} value={b.label}>
                    {formatLabel(b.label)} ({b.record_count})
                  </option>
                ))}
              </select>

              <div className="flex items-center gap-2 md:col-span-6">
                <button
                  type="submit"
                  className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800"
                >
                  <Search className="h-3.5 w-3.5" />
                  Search
                </button>
                {hasAnyFilters && (
                  <button
                    type="button"
                    onClick={resetFilters}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    Reset Filters
                  </button>
                )}
                {feedback && (
                  <span className="ml-auto text-xs text-slate-500">
                    Showing{" "}
                    <strong>
                      {feedback.total_count === 0 ? 0 : feedback.offset + 1}–
                      {feedback.offset + feedback.items.length}
                    </strong>{" "}
                    of <strong>{feedback.total_count}</strong> matching record(s)
                  </span>
                )}
              </div>
            </form>
          </section>

          {/* Feedback Explorer List */}
          <section className="space-y-3">
            {feedbackQuery.isLoading ? (
              <div className="flex items-center justify-center gap-2 rounded-xl border border-slate-200 bg-white p-8 text-xs text-slate-500">
                <Loader2 className="h-4 w-4 animate-spin" /> Searching feedback...
              </div>
            ) : feedbackQuery.isError ? (
              <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800">
                {feedbackQuery.error.message}
              </div>
            ) : !feedback || feedback.items.length === 0 ? (
              <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-xs text-slate-500">
                No feedback records match the current search or filter criteria.
              </div>
            ) : (
              <>
                {feedback.items.map((item) => {
                  const isExpanded = expandedId === item.id;
                  const canExpand = item.body.length > item.excerpt.length;
                  return (
                    <article
                      key={item.id}
                      className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0 flex-1">
                          <h3 className="text-sm font-semibold text-slate-900">{item.subject}</h3>
                          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                            {provenanceBadge(item.provenance)}
                            <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700">
                              {formatLabel(item.category)}
                            </span>
                            {sentimentBadge(item.sentiment)}
                            <span
                              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                item.segment === "unavailable"
                                  ? "border border-dashed border-slate-300 text-slate-500"
                                  : "bg-sky-50 text-sky-700"
                              }`}
                            >
                              Segment: {formatLabel(item.segment)}
                            </span>
                            {item.customer_name && (
                              <span className="text-[11px] text-slate-500">
                                · Account: <strong className="text-slate-700">{item.customer_name}</strong>
                              </span>
                            )}
                          </div>
                        </div>
                        <span className="shrink-0 text-[11px] text-slate-400">
                          {formatDate(item.created_at)}
                        </span>
                      </div>

                      <p className="mt-2.5 whitespace-pre-wrap text-xs leading-relaxed text-slate-700">
                        {isExpanded ? item.body : item.excerpt}
                      </p>

                      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5 text-[11px]">
                        <div className="flex flex-wrap items-center gap-3 text-slate-400">
                          <span className="font-mono">{item.source_ref}</span>
                          {item.external_id && (
                            <span className="font-mono">ext:{item.external_id}</span>
                          )}
                        </div>
                        <div className="flex items-center gap-3">
                          {canExpand && (
                            <button
                              type="button"
                              onClick={() => setExpandedId(isExpanded ? null : item.id)}
                              className="inline-flex items-center gap-1 font-medium text-slate-600 hover:text-slate-900"
                            >
                              {isExpanded ? (
                                <>
                                  Show less <ChevronUp className="h-3.5 w-3.5" />
                                </>
                              ) : (
                                <>
                                  Read full body <ChevronDown className="h-3.5 w-3.5" />
                                </>
                              )}
                            </button>
                          )}
                          {item.source_url && (
                            <a
                              href={item.source_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 font-medium text-indigo-600 hover:text-indigo-800"
                            >
                              View source <ExternalLink className="h-3.5 w-3.5" />
                            </a>
                          )}
                        </div>
                      </div>
                    </article>
                  );
                })}

                {/* Pagination */}
                <div className="flex items-center justify-between rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-xs">
                  <button
                    type="button"
                    disabled={offset === 0}
                    onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1 font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                    Previous
                  </button>
                  <span className="text-slate-500">
                    Page {Math.floor(offset / PAGE_SIZE) + 1} of{" "}
                    {Math.max(1, Math.ceil(feedback.total_count / PAGE_SIZE))}
                  </span>
                  <button
                    type="button"
                    disabled={!feedback.has_more}
                    onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1 font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    Next
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </>
            )}
          </section>
        </>
      )}
    </div>
  );
}
