"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Clock,
  ExternalLink,
  Globe,
  Info,
  Loader2,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import {
  createWorkspaceCompetitorApi,
  deleteCompetitorApi,
  fetchCompetitorDetail,
  fetchWorkspaceCompetitors,
  runCompetitorResearchApi,
  type CompetitorProfileRecord,
  type FeatureComparisonStatus,
} from "@/lib/api";

const STATUS_BADGE_STYLES: Record<FeatureComparisonStatus, string> = {
  confirmed: "border-emerald-200 bg-emerald-50 text-emerald-800",
  unavailable: "border-slate-200 bg-slate-100 text-slate-700",
  uncertain: "border-amber-200 bg-amber-50 text-amber-800",
  unsupported: "border-rose-200 bg-rose-50 text-rose-800",
};

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) {
    return "Never researched";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function CompetitorsPage() {
  const { accessToken } = useAuth();
  const { workspaceId, workspace } = useWorkspace();
  const queryClient = useQueryClient();

  const canMutate = workspace?.role === "admin" || workspace?.role === "pm";

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [showAddForm, setShowAddForm] = useState<boolean>(false);
  const [name, setName] = useState<string>("");
  const [websiteUrl, setWebsiteUrl] = useState<string>("");
  const [pricingUrl, setPricingUrl] = useState<string>("");
  const [docsUrl, setDocsUrl] = useState<string>("");
  const [notes, setNotes] = useState<string>("");
  const [researchingId, setResearchingId] = useState<string | null>(null);

  const listQuery = useQuery({
    queryKey: ["competitors", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceCompetitors(workspaceId, accessToken ?? "", signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const competitors = listQuery.data?.items ?? [];
  const activeId =
    selectedId && competitors.some((c) => c.id === selectedId)
      ? selectedId
      : (competitors[0]?.id ?? null);

  const detailQuery = useQuery({
    queryKey: ["competitor-detail", workspaceId, activeId],
    queryFn: ({ signal }) =>
      fetchCompetitorDetail(workspaceId, activeId ?? "", accessToken ?? "", signal),
    enabled: Boolean(accessToken && workspaceId && activeId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const createMutation = useMutation({
    mutationFn: () =>
      createWorkspaceCompetitorApi(
        workspaceId,
        {
          name: name.trim(),
          website_url: websiteUrl.trim(),
          pricing_url: pricingUrl.trim() || null,
          docs_url: docsUrl.trim() || null,
          notes: notes.trim(),
        },
        accessToken ?? "",
      ),
    onSuccess: (created: CompetitorProfileRecord) => {
      setName("");
      setWebsiteUrl("");
      setPricingUrl("");
      setDocsUrl("");
      setNotes("");
      setShowAddForm(false);
      setSelectedId(created.id);
      void queryClient.invalidateQueries({ queryKey: ["competitors", workspaceId] });
    },
  });

  const researchMutation = useMutation({
    mutationFn: async (competitorId: string) => {
      setResearchingId(competitorId);
      return runCompetitorResearchApi(workspaceId, competitorId, accessToken ?? "");
    },
    onSuccess: (updated) => {
      setSelectedId(updated.profile.id);
      queryClient.setQueryData(
        ["competitor-detail", workspaceId, updated.profile.id],
        updated,
      );
      void queryClient.invalidateQueries({ queryKey: ["competitors", workspaceId] });
    },
    onSettled: () => {
      setResearchingId(null);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (competitorId: string) =>
      deleteCompetitorApi(workspaceId, competitorId, accessToken ?? ""),
    onSuccess: (_data, deletedId) => {
      if (selectedId === deletedId) {
        setSelectedId(null);
      }
      queryClient.removeQueries({ queryKey: ["competitor-detail", workspaceId, deletedId] });
      void queryClient.invalidateQueries({ queryKey: ["competitors", workspaceId] });
    },
  });

  function handleCreateSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || !websiteUrl.trim()) {
      return;
    }
    createMutation.mutate();
  }

  const detail = detailQuery.data ?? null;
  const analysis = detail?.latest_analysis ?? null;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <Globe className="h-5 w-5 text-indigo-600" />
            <h1 className="text-xl font-bold tracking-tight text-slate-900">
              Competitive Intelligence
            </h1>
          </div>
          <p className="mt-1 text-sm text-slate-600">
            Track approved public competitor websites, pricing pages, and documentation with dated
            evidence snapshots and feature matrices.
          </p>
        </div>

        {canMutate && (
          <button
            type="button"
            onClick={() => setShowAddForm((prev) => !prev)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-sm font-semibold text-white shadow-xs transition hover:bg-indigo-700"
          >
            <Plus className="h-4 w-4" />
            {showAddForm ? "Close Form" : "Add Competitor"}
          </button>
        )}
      </div>

      {/* Privacy & SSRF Boundary Banner */}
      <div className="flex items-start gap-2.5 rounded-xl border border-indigo-100 bg-indigo-50/70 px-4 py-3 text-xs text-indigo-900">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600" />
        <p>
          <span className="font-semibold">Public-Source Isolation Active:</span> Only approved
          public <code className="rounded bg-white/80 px-1 py-0.5">https://</code> URLs are
          fetched. Zero confidential workspace customer names, support tickets, or private metrics
          are ever sent to external research services.
        </p>
      </div>

      {/* Add Competitor Form (admin/pm only) */}
      {canMutate && showAddForm && (
        <form
          onSubmit={handleCreateSubmit}
          className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs"
        >
          <h2 className="text-sm font-semibold text-slate-900">Add Competitor Profile</h2>
          <p className="mt-0.5 text-xs text-slate-500">
            Provide public HTTPS URLs only (private IPs, localhost, and http:// URLs are blocked).
          </p>

          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <div>
              <label className="block text-xs font-medium text-slate-700">
                Competitor Name *
              </label>
              <input
                type="text"
                required
                minLength={2}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. PostHog, Linear, Mixpanel"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700">
                Public Website URL *
              </label>
              <input
                type="url"
                required
                value={websiteUrl}
                onChange={(e) => setWebsiteUrl(e.target.value)}
                placeholder="https://example.com"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700">
                Pricing Page URL (optional)
              </label>
              <input
                type="url"
                value={pricingUrl}
                onChange={(e) => setPricingUrl(e.target.value)}
                placeholder="https://example.com/pricing"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700">
                Documentation URL (optional)
              </label>
              <input
                type="url"
                value={docsUrl}
                onChange={(e) => setDocsUrl(e.target.value)}
                placeholder="https://example.com/docs"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div className="sm:col-span-2">
              <label className="block text-xs font-medium text-slate-700">Notes (optional)</label>
              <input
                type="text"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Segment focus, positioning context, or key features to compare"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          {createMutation.isError && (
            <div className="mt-3 flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span>
                {createMutation.error instanceof Error
                  ? createMutation.error.message
                  : "Failed to create competitor profile."}
              </span>
            </div>
          )}

          <div className="mt-4 flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowAddForm(false)}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={createMutation.isPending}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
            >
              {createMutation.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              Save Competitor
            </button>
          </div>
        </form>
      )}

      {/* Main Master-Detail Layout */}
      {listQuery.isLoading ? (
        <div className="flex items-center justify-center rounded-xl border border-slate-200 bg-white py-16 text-sm text-slate-500">
          <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
          Loading competitor profiles...
        </div>
      ) : listQuery.isError ? (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700">
          Failed to load competitor profiles. Please refresh.
        </div>
      ) : competitors.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <Globe className="mx-auto h-8 w-8 text-slate-400" />
          <h2 className="mt-3 text-sm font-semibold text-slate-900">
            No competitor profiles yet
          </h2>
          <p className="mt-1 text-xs text-slate-500">
            Add approved public competitor URLs to capture dated snapshots, feature matrices, and
            competitive gaps for this workspace.
          </p>
          {canMutate && (
            <button
              type="button"
              onClick={() => setShowAddForm(true)}
              className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
            >
              <Plus className="h-3.5 w-3.5" />
              Add First Competitor
            </button>
          )}
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-12">
          {/* Left Rail: Competitor Profiles */}
          <div className="space-y-3 lg:col-span-4">
            {competitors.map((comp) => {
              const isSelected = comp.id === activeId;
              const isResearching = researchingId === comp.id;
              return (
                <div
                  key={comp.id}
                  onClick={() => setSelectedId(comp.id)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      setSelectedId(comp.id);
                    }
                  }}
                  className={`cursor-pointer rounded-xl border p-4 transition ${
                    isSelected
                      ? "border-indigo-500 bg-indigo-50/40 ring-1 ring-indigo-500"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <h3 className="truncate text-sm font-semibold text-slate-900">{comp.name}</h3>
                      <p className="truncate text-xs text-slate-500">{comp.website_url}</p>
                    </div>
                    {comp.has_analysis ? (
                      <span className="shrink-0 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                        Analyzed
                      </span>
                    ) : (
                      <span className="shrink-0 rounded-full border border-slate-200 bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-600">
                        Pending
                      </span>
                    )}
                  </div>

                  <div className="mt-3 flex items-center gap-1.5 text-[11px] text-slate-500">
                    <Clock className="h-3.5 w-3.5 shrink-0" />
                    <span>{formatDateTime(comp.last_fetched_at)}</span>
                    <span>·</span>
                    <span>{comp.snapshot_count} snapshots</span>
                  </div>

                  {canMutate && (
                    <div
                      className="mt-3 flex items-center gap-2 border-t border-slate-100 pt-3"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        disabled={researchMutation.isPending}
                        onClick={() => researchMutation.mutate(comp.id)}
                        className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                      >
                        {isResearching ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RefreshCw className="h-3.5 w-3.5" />
                        )}
                        {isResearching ? "Researching..." : "Run Research"}
                      </button>
                      <button
                        type="button"
                        disabled={deleteMutation.isPending}
                        onClick={() => deleteMutation.mutate(comp.id)}
                        aria-label={`Delete ${comp.name}`}
                        className="inline-flex items-center justify-center rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {/* Right Panel: Selected Competitor Intelligence Detail */}
          <div className="space-y-5 lg:col-span-8">
            {researchMutation.isError && (
              <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>
                  {researchMutation.error instanceof Error
                    ? researchMutation.error.message
                    : "Competitor research run failed."}
                </span>
              </div>
            )}

            {detailQuery.isLoading || !detail ? (
              <div className="flex items-center justify-center rounded-xl border border-slate-200 bg-white py-16 text-sm text-slate-500">
                <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
                Loading competitor intelligence...
              </div>
            ) : (
              <>
                {/* Profile Header Card */}
                <div className="rounded-xl border border-slate-200 bg-white p-5">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <h2 className="text-lg font-bold text-slate-900">{detail.profile.name}</h2>
                      {detail.profile.notes && (
                        <p className="mt-1 text-xs text-slate-600">{detail.profile.notes}</p>
                      )}
                      <div className="mt-2.5 flex flex-wrap gap-2 text-xs">
                        {[
                          { label: "Website", url: detail.profile.website_url },
                          { label: "Pricing", url: detail.profile.pricing_url },
                          { label: "Docs", url: detail.profile.docs_url },
                        ]
                          .filter((item): item is { label: string; url: string } => Boolean(item.url))
                          .map((link) => (
                            <a
                              key={link.label}
                              href={link.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 font-medium text-indigo-700 hover:bg-indigo-50"
                            >
                              {link.label}
                              <ExternalLink className="h-3 w-3" />
                            </a>
                          ))}
                      </div>
                    </div>

                    {canMutate && (
                      <button
                        type="button"
                        disabled={researchMutation.isPending}
                        onClick={() => researchMutation.mutate(detail.profile.id)}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                      >
                        {researchingId === detail.profile.id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Sparkles className="h-3.5 w-3.5" />
                        )}
                        {analysis ? "Refresh Research" : "Run Research & Analysis"}
                      </button>
                    )}
                  </div>
                </div>

                {!analysis ? (
                  <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
                    <Sparkles className="mx-auto h-7 w-7 text-indigo-400" />
                    <p className="mt-2 text-sm font-semibold text-slate-900">
                      No analysis generated yet
                    </p>
                    <p className="mt-1 text-xs text-slate-500">
                      Click <span className="font-semibold">Run Research &amp; Analysis</span> to
                      fetch approved public pages and extract pricing, feature coverage, and
                      competitive gaps.
                    </p>
                  </div>
                ) : (
                  <>
                    {/* Pricing Summary */}
                    <section className="rounded-xl border border-slate-200 bg-white p-5">
                      <div className="flex items-center justify-between gap-2">
                        <h3 className="text-sm font-semibold text-slate-900">Pricing Summary</h3>
                        <span className="text-[11px] text-slate-500">
                          Analyzed {formatDateTime(analysis.analyzed_at)}
                        </span>
                      </div>
                      <p className="mt-2 text-sm leading-relaxed text-slate-700">
                        {analysis.pricing_summary}
                      </p>
                    </section>

                    {/* Feature Comparison Matrix */}
                    <section className="rounded-xl border border-slate-200 bg-white p-5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <h3 className="text-sm font-semibold text-slate-900">
                          Feature Comparison Matrix
                        </h3>
                        <div className="flex flex-wrap gap-1.5 text-[10px] font-semibold">
                          {(
                            ["confirmed", "unavailable", "uncertain", "unsupported"] as const
                          ).map((st) => (
                            <span
                              key={st}
                              className={`rounded-full border px-2 py-0.5 capitalize ${STATUS_BADGE_STYLES[st]}`}
                            >
                              {st}
                            </span>
                          ))}
                        </div>
                      </div>

                      {analysis.feature_matrix.length === 0 ? (
                        <p className="mt-3 text-xs text-slate-500">
                          No feature cells extracted from fetched snapshots.
                        </p>
                      ) : (
                        <div className="mt-3 overflow-x-auto">
                          <table className="w-full border-collapse text-left text-xs">
                            <thead>
                              <tr className="border-b border-slate-200 text-slate-500">
                                <th className="py-2 pr-3 font-semibold">Feature</th>
                                <th className="py-2 pr-3 font-semibold">Status</th>
                                <th className="py-2 pr-3 font-semibold">Evidence Notes</th>
                                <th className="py-2 font-semibold">Source &amp; Date</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-100">
                              {analysis.feature_matrix.map((cell, idx) => (
                                <tr key={`${cell.feature_name}-${idx}`}>
                                  <td className="py-2.5 pr-3 font-medium text-slate-900">
                                    {cell.feature_name}
                                  </td>
                                  <td className="py-2.5 pr-3">
                                    <span
                                      className={`inline-block rounded-full border px-2 py-0.5 text-[10px] font-semibold capitalize ${STATUS_BADGE_STYLES[cell.status]}`}
                                    >
                                      {cell.status}
                                    </span>
                                  </td>
                                  <td className="py-2.5 pr-3 text-slate-600">{cell.notes || "—"}</td>
                                  <td className="py-2.5">
                                    <a
                                      href={cell.source_url}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      className="inline-flex items-center gap-1 font-medium text-indigo-600 hover:underline"
                                    >
                                      Source
                                      <ExternalLink className="h-3 w-3" />
                                    </a>
                                    <p className="text-[10px] text-slate-400">
                                      {cell.fetched_at.slice(0, 10)}
                                    </p>
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </section>

                    {/* Competitive Gaps */}
                    <section className="rounded-xl border border-slate-200 bg-white p-5">
                      <h3 className="text-sm font-semibold text-slate-900">
                        Competitive Gaps &amp; Opportunities
                      </h3>
                      {analysis.competitive_gaps.length === 0 ? (
                        <p className="mt-2 text-xs text-slate-500">
                          No specific competitive gaps extracted from the current snapshots.
                        </p>
                      ) : (
                        <div className="mt-3 space-y-3">
                          {analysis.competitive_gaps.map((gap, idx) => (
                            <div
                              key={`${gap.gap_title}-${idx}`}
                              className="rounded-lg border border-slate-200 bg-slate-50/70 p-3.5"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <h4 className="text-xs font-semibold text-slate-900">
                                  {gap.gap_title}
                                </h4>
                                <a
                                  href={gap.evidence_ref}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1 text-[11px] font-medium text-indigo-600 hover:underline"
                                >
                                  Public Evidence
                                  <ExternalLink className="h-3 w-3" />
                                </a>
                              </div>
                              <p className="mt-1 text-xs text-slate-700">{gap.description}</p>
                              {gap.confidence_note && (
                                <p className="mt-1.5 text-[11px] text-slate-500">
                                  {gap.confidence_note}
                                </p>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </section>

                    {/* Limitations & Freshness Disclaimers */}
                    {analysis.limitations.length > 0 && (
                      <section className="rounded-xl border border-amber-200 bg-amber-50/60 p-4">
                        <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-900">
                          <Info className="h-4 w-4" />
                          Freshness &amp; Coverage Limitations
                        </div>
                        <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-amber-900/90">
                          {analysis.limitations.map((lim, idx) => (
                            <li key={idx}>{lim}</li>
                          ))}
                        </ul>
                      </section>
                    )}
                  </>
                )}

                {/* Dated Source Snapshots */}
                <section className="rounded-xl border border-slate-200 bg-white p-5">
                  <h3 className="text-sm font-semibold text-slate-900">
                    Dated Source Snapshots ({detail.snapshots.length})
                  </h3>
                  {detail.snapshots.length === 0 ? (
                    <p className="mt-2 text-xs text-slate-500">
                      No snapshots fetched yet for this competitor.
                    </p>
                  ) : (
                    <div className="mt-3 space-y-3">
                      {detail.snapshots.map((snap) => (
                        <details
                          key={snap.id}
                          className="rounded-lg border border-slate-200 bg-slate-50/50 p-3"
                        >
                          <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 text-xs">
                            <span className="font-semibold text-slate-900">
                              {snap.title || snap.source_url}
                            </span>
                            <span className="flex items-center gap-2 text-[11px] text-slate-500">
                              <span className="rounded border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-[10px]">
                                {snap.provider}
                              </span>
                              <span>{formatDateTime(snap.fetched_at)}</span>
                            </span>
                          </summary>
                          <div className="mt-2.5 space-y-2 border-t border-slate-200 pt-2.5 text-xs">
                            <a
                              href={snap.source_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 font-medium text-indigo-600 hover:underline"
                            >
                              {snap.source_url}
                              <ExternalLink className="h-3 w-3" />
                            </a>
                            <p className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-white p-2.5 font-mono text-[11px] text-slate-700">
                              {snap.extracted_text.slice(0, 1200)}
                              {snap.extracted_text.length > 1200 ? "..." : ""}
                            </p>
                          </div>
                        </details>
                      ))}
                    </div>
                  )}
                </section>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
