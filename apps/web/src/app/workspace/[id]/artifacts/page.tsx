"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Archive,
  Check,
  CheckCircle2,
  Copy,
  Edit3,
  FileText,
  Info,
  Loader2,
  Save,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import {
  createWorkspaceApprovalApi,
  fetchWorkspaceArtifacts,
  fetchWorkspaceOpportunities,
  generateWorkspaceArtifactApi,
  updateWorkspaceArtifactApi,
  type ArtifactStatus,
  type ArtifactType,
  type ProductArtifactRecord,
} from "@/lib/api";

const ARTIFACT_TYPE_LABELS: Record<ArtifactType, string> = {
  prd: "PRD",
  user_stories: "User Stories",
  experiment_plan: "Experiment Plan",
  backlog_items: "Backlog Items",
};

const STATUS_BADGES: Record<ArtifactStatus, string> = {
  draft: "border-amber-200 bg-amber-50 text-amber-800",
  approved: "border-emerald-200 bg-emerald-50 text-emerald-800",
  archived: "border-slate-200 bg-slate-100 text-slate-600",
};

export default function ProductArtifactsPage() {
  const { accessToken } = useAuth();
  const { workspaceId, workspace } = useWorkspace();
  const queryClient = useQueryClient();

  const canMutate = workspace?.role === "admin" || workspace?.role === "pm";

  const [typeFilter, setTypeFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  // Generation form state
  const [selectedOppId, setSelectedOppId] = useState<string>("");
  const [artifactType, setArtifactType] = useState<ArtifactType>("prd");
  const [instructions, setInstructions] = useState<string>("");

  // Inline edit state
  const [isEditing, setIsEditing] = useState<boolean>(false);
  const [editTitle, setEditTitle] = useState<string>("");
  const [editMarkdown, setEditMarkdown] = useState<string>("");
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // V4-S1: Propose GitHub Issue from approved artifact
  const [showGhForm, setShowGhForm] = useState<boolean>(false);
  const [ghRepo, setGhRepo] = useState<string>("");
  const [ghTitle, setGhTitle] = useState<string>("");
  const [ghBody, setGhBody] = useState<string>("");
  const [ghLabels, setGhLabels] = useState<string>("");
  const [ghProposedId, setGhProposedId] = useState<string | null>(null);

  const oppsQuery = useQuery({
    queryKey: ["opportunities", workspaceId, "all"],
    queryFn: ({ signal }) => fetchWorkspaceOpportunities(workspaceId, "", accessToken ?? "", signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const artifactsQuery = useQuery({
    queryKey: ["artifacts", workspaceId, typeFilter, statusFilter],
    queryFn: ({ signal }) =>
      fetchWorkspaceArtifacts(
        workspaceId,
        accessToken ?? "",
        { artifact_type: typeFilter, status: statusFilter },
        signal,
      ),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 20_000,
    refetchOnWindowFocus: false,
  });

  const opportunities = oppsQuery.data?.items ?? [];
  const effectiveOppId =
    selectedOppId && opportunities.some((o) => o.id === selectedOppId)
      ? selectedOppId
      : (opportunities[0]?.id ?? "");

  const artifacts = artifactsQuery.data?.items ?? [];
  const activeArtifact: ProductArtifactRecord | null =
    (selectedId ? artifacts.find((a) => a.id === selectedId) : null) ?? artifacts[0] ?? null;

  const generateMutation = useMutation({
    mutationFn: () =>
      generateWorkspaceArtifactApi(
        workspaceId,
        effectiveOppId,
        {
          artifact_type: artifactType,
          additional_instructions: instructions.trim() || null,
        },
        accessToken ?? "",
      ),
    onSuccess: (created) => {
      setInstructions("");
      setSelectedId(created.id);
      setIsEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["artifacts", workspaceId] });
    },
  });

  const proposeGithubMutation = useMutation({
    mutationFn: () =>
      createWorkspaceApprovalApi(
        workspaceId,
        {
          action_type: "create_github_issue",
          title: ghTitle.trim(),
          payload_json: {
            target_repo: ghRepo.trim(),
            title: ghTitle.trim(),
            body: ghBody.trim(),
            labels: ghLabels
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean),
          },
        },
        accessToken ?? "",
      ),
    onSuccess: (created) => {
      setGhProposedId(created.id);
      setShowGhForm(false);
      void queryClient.invalidateQueries({ queryKey: ["workspace-approvals", workspaceId] });
    },
  });

  const updateMutation = useMutation({
    mutationFn: (payload: {
      artifactId: string;
      title?: string;
      content_markdown?: string;
      status?: ArtifactStatus;
    }) =>
      updateWorkspaceArtifactApi(
        workspaceId,
        payload.artifactId,
        {
          title: payload.title,
          content_markdown: payload.content_markdown,
          status: payload.status,
        },
        accessToken ?? "",
      ),
    onSuccess: (updated) => {
      setSelectedId(updated.id);
      setIsEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["artifacts", workspaceId] });
    },
  });

  function handleGenerate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!effectiveOppId) {
      return;
    }
    generateMutation.mutate();
  }

  function startEditing(art: ProductArtifactRecord) {
    setEditTitle(art.title);
    setEditMarkdown(art.content_markdown);
    setIsEditing(true);
  }

  async function handleCopyMarkdown(art: ProductArtifactRecord) {
    try {
      await navigator.clipboard.writeText(art.content_markdown);
      setCopiedId(art.id);
      setTimeout(() => setCopiedId((prev) => (prev === art.id ? null : prev)), 2000);
    } catch {
      // Ignore clipboard failures in restricted contexts
    }
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <div className="flex items-center gap-2">
          <FileText className="h-5 w-5 text-indigo-600" />
          <h1 className="text-xl font-bold tracking-tight text-slate-900">Product Artifacts</h1>
        </div>
        <p className="mt-1 text-sm text-slate-600">
          Generate evidence-grounded PRDs, User Stories, Experiment Plans, and Backlog Items from
          prioritized opportunities, verified by an independent clean-context Critic Agent.
        </p>
      </div>

      {/* Generate Draft Artifact Card (admin / pm) */}
      {canMutate && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
            <Sparkles className="h-4 w-4 text-indigo-600" />
            Generate Draft Artifact
          </div>

          {oppsQuery.isLoading ? (
            <div className="mt-3 flex items-center text-xs text-slate-500">
              <Loader2 className="mr-2 h-3.5 w-3.5 animate-spin text-indigo-600" />
              Loading workspace opportunities...
            </div>
          ) : opportunities.length === 0 ? (
            <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-dashed border-slate-300 bg-slate-50 p-4 text-xs text-slate-600">
              <span>
                No opportunities found in this workspace yet. Discover or create an opportunity
                first to generate grounded artifacts.
              </span>
              <Link
                href={`/workspace/${workspaceId}/opportunities`}
                className="rounded-lg bg-indigo-600 px-3 py-1.5 font-semibold text-white hover:bg-indigo-700"
              >
                Go to Opportunity Hub
              </Link>
            </div>
          ) : (
            <form onSubmit={handleGenerate} className="mt-4 grid gap-4 md:grid-cols-12">
              <div className="md:col-span-5">
                <label className="block text-xs font-medium text-slate-700">
                  Source Opportunity
                </label>
                <select
                  value={effectiveOppId}
                  onChange={(e) => setSelectedOppId(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:border-indigo-500 focus:outline-none"
                >
                  {opportunities.map((opp) => (
                    <option key={opp.id} value={opp.id}>
                      {opp.title} ({opp.status})
                    </option>
                  ))}
                </select>
              </div>

              <div className="md:col-span-3">
                <label className="block text-xs font-medium text-slate-700">Artifact Type</label>
                <select
                  value={artifactType}
                  onChange={(e) => setArtifactType(e.target.value as ArtifactType)}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs focus:border-indigo-500 focus:outline-none"
                >
                  <option value="prd">PRD</option>
                  <option value="user_stories">User Stories</option>
                  <option value="experiment_plan">Experiment Plan</option>
                  <option value="backlog_items">Backlog Items</option>
                </select>
              </div>

              <div className="md:col-span-4">
                <label className="block text-xs font-medium text-slate-700">
                  Optional PM Instructions
                </label>
                <input
                  type="text"
                  value={instructions}
                  onChange={(e) => setInstructions(e.target.value)}
                  placeholder="e.g. Emphasize enterprise SLA & rollback safety"
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 md:col-span-12">
                <p className="text-[11px] text-slate-500">
                  Generating a new artifact for the same opportunity &amp; type creates an incremented
                  version (<code className="rounded bg-slate-100 px-1">v1 → v2</code>) while
                  preserving history.
                </p>
                <button
                  type="submit"
                  disabled={generateMutation.isPending || !effectiveOppId}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                >
                  {generateMutation.isPending ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Sparkles className="h-3.5 w-3.5" />
                  )}
                  {generateMutation.isPending ? "Generating & Reviewing..." : "Generate Draft"}
                </button>
              </div>
            </form>
          )}

          {generateMutation.isError && (
            <div className="mt-3 flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span>
                {generateMutation.error instanceof Error
                  ? generateMutation.error.message
                  : "Artifact generation failed."}
              </span>
            </div>
          )}
        </section>
      )}

      {/* Filters */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="font-medium text-slate-600">Type:</span>
          {["all", "prd", "user_stories", "experiment_plan", "backlog_items"].map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setTypeFilter(t)}
              className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                typeFilter === t
                  ? "bg-indigo-600 text-white"
                  : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-100"
              }`}
            >
              {t === "all" ? "All Types" : ARTIFACT_TYPE_LABELS[t as ArtifactType]}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="font-medium text-slate-600">Status:</span>
          {["all", "draft", "approved", "archived"].map((st) => (
            <button
              key={st}
              type="button"
              onClick={() => setStatusFilter(st)}
              className={`rounded-full px-3 py-1 text-xs font-medium capitalize transition ${
                statusFilter === st
                  ? "bg-slate-900 text-white"
                  : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-100"
              }`}
            >
              {st === "all" ? "All Statuses" : st}
            </button>
          ))}
        </div>
      </div>

      {/* Artifacts Library + Inspector */}
      {artifactsQuery.isLoading ? (
        <div className="flex items-center justify-center rounded-xl border border-slate-200 bg-white py-16 text-sm text-slate-500">
          <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
          Loading artifacts library...
        </div>
      ) : artifacts.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <FileText className="mx-auto h-8 w-8 text-slate-400" />
          <h2 className="mt-3 text-sm font-semibold text-slate-900">No product artifacts yet</h2>
          <p className="mt-1 text-xs text-slate-500">
            Generate a PRD, User Stories, Experiment Plan, or Backlog Items draft from any
            workspace opportunity above.
          </p>
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-12">
          {/* Left Rail: Library */}
          <div className="space-y-2.5 lg:col-span-4">
            {artifacts.map((art) => {
              const isSelected = activeArtifact?.id === art.id;
              return (
                <button
                  key={art.id}
                  type="button"
                  onClick={() => {
                    setSelectedId(art.id);
                    setIsEditing(false);
                  }}
                  className={`w-full rounded-xl border p-3.5 text-left transition ${
                    isSelected
                      ? "border-indigo-500 bg-indigo-50/40 ring-1 ring-indigo-500"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <h3 className="line-clamp-2 text-xs font-semibold text-slate-900">
                      {art.title}
                    </h3>
                    <span
                      className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold capitalize ${STATUS_BADGES[art.status]}`}
                    >
                      {art.status}
                    </span>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10px]">
                    <span className="rounded bg-indigo-50 px-1.5 py-0.5 font-semibold text-indigo-700">
                      {ARTIFACT_TYPE_LABELS[art.artifact_type]}
                    </span>
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono font-semibold text-slate-700">
                      v{art.version}
                    </span>
                    {art.critic_review && (
                      <span
                        className={`rounded px-1.5 py-0.5 font-semibold ${
                          art.critic_review.verdict === "pass"
                            ? "bg-emerald-50 text-emerald-700"
                            : "bg-amber-50 text-amber-700"
                        }`}
                      >
                        Critic: {art.critic_review.verdict === "pass" ? "Pass" : "Revise"}
                      </span>
                    )}
                  </div>
                  {art.opportunity_title && (
                    <p className="mt-1.5 truncate text-[11px] text-slate-500">
                      Opp: {art.opportunity_title}
                    </p>
                  )}
                </button>
              );
            })}
          </div>

          {/* Right Panel: Inspector, Editor & Critic Review */}
          {activeArtifact && (
            <div className="space-y-4 lg:col-span-8">
              {/* Action Bar & Governance Notice */}
              <div className="rounded-xl border border-slate-200 bg-white p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded bg-indigo-50 px-2 py-0.5 text-xs font-semibold text-indigo-700">
                        {ARTIFACT_TYPE_LABELS[activeArtifact.artifact_type]}
                      </span>
                      <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-xs font-semibold text-slate-700">
                        v{activeArtifact.version}
                      </span>
                      <span
                        className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold capitalize ${STATUS_BADGES[activeArtifact.status]}`}
                      >
                        {activeArtifact.status}
                      </span>
                    </div>
                    <h2 className="mt-2 text-lg font-bold text-slate-900">
                      {activeArtifact.title}
                    </h2>
                    {activeArtifact.approved_at && (
                      <p className="mt-1 text-[11px] text-emerald-700">
                        Approved internally on{" "}
                        {new Date(activeArtifact.approved_at).toLocaleString()}
                      </p>
                    )}
                    {ghProposedId && (
                      <div className="mt-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900">
                        GitHub Issue proposal queued for human approval.{" "}
                        <Link
                          href={`/workspace/${workspaceId}/agents`}
                          className="font-semibold underline hover:text-emerald-700"
                        >
                          Review &amp; Approve in Agent Control Center →
                        </Link>
                      </div>
                    )}
                    {showGhForm && canMutate && activeArtifact.status === "approved" && (
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          proposeGithubMutation.mutate();
                        }}
                        className="mt-3 space-y-2.5 rounded-lg border border-indigo-200 bg-indigo-50/40 p-3 text-xs"
                      >
                        <p className="font-semibold text-indigo-950">
                          Propose Tier-3 GitHub Issue (requires approval on Agent Control Center)
                        </p>
                        <div className="grid gap-2 sm:grid-cols-2">
                          <div>
                            <label className="block text-[11px] font-medium text-slate-700">
                              Allow-listed Target Repo (owner/repo) *
                            </label>
                            <input
                              type="text"
                              required
                              value={ghRepo}
                              onChange={(e) => setGhRepo(e.target.value)}
                              placeholder="owner/productpulse-v4-sandbox"
                              className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                            />
                          </div>
                          <div>
                            <label className="block text-[11px] font-medium text-slate-700">
                              Labels (comma-separated)
                            </label>
                            <input
                              type="text"
                              value={ghLabels}
                              onChange={(e) => setGhLabels(e.target.value)}
                              placeholder="productpulse, prd"
                              className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                            />
                          </div>
                        </div>
                        <div>
                          <label className="block text-[11px] font-medium text-slate-700">
                            Issue Title *
                          </label>
                          <input
                            type="text"
                            required
                            minLength={3}
                            value={ghTitle}
                            onChange={(e) => setGhTitle(e.target.value)}
                            className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                          />
                        </div>
                        <div>
                          <label className="block text-[11px] font-medium text-slate-700">
                            Issue Body (Markdown) *
                          </label>
                          <textarea
                            required
                            rows={4}
                            value={ghBody}
                            onChange={(e) => setGhBody(e.target.value)}
                            className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-[11px]"
                          />
                        </div>
                        {proposeGithubMutation.isError && (
                          <p className="text-[11px] text-rose-700">
                            {proposeGithubMutation.error instanceof Error
                              ? proposeGithubMutation.error.message
                              : "Failed to propose GitHub issue."}
                          </p>
                        )}
                        <div className="flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => setShowGhForm(false)}
                            className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700"
                          >
                            Cancel
                          </button>
                          <button
                            type="submit"
                            disabled={proposeGithubMutation.isPending}
                            className="inline-flex items-center gap-1 rounded bg-indigo-600 px-3 py-1 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                          >
                            {proposeGithubMutation.isPending && (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            )}
                            Queue for Approval
                          </button>
                        </div>
                      </form>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => void handleCopyMarkdown(activeArtifact)}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                    >
                      {copiedId === activeArtifact.id ? (
                        <Check className="h-3.5 w-3.5 text-emerald-600" />
                      ) : (
                        <Copy className="h-3.5 w-3.5" />
                      )}
                      {copiedId === activeArtifact.id ? "Copied" : "Copy Markdown"}
                    </button>

                    {canMutate && !isEditing && (
                      <button
                        type="button"
                        onClick={() => startEditing(activeArtifact)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                      >
                        <Edit3 className="h-3.5 w-3.5" />
                        Edit
                      </button>
                    )}

                    {canMutate && activeArtifact.status === "approved" && (
                      <button
                        type="button"
                        onClick={() => {
                          setGhProposedId(null);
                          setGhTitle(activeArtifact.title);
                          setGhBody(activeArtifact.content_markdown.slice(0, 4000));
                          setShowGhForm((prev) => !prev);
                        }}
                        className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700"
                      >
                        Propose GitHub Issue
                      </button>
                    )}

                    {canMutate && activeArtifact.status !== "approved" && (
                      <button
                        type="button"
                        disabled={updateMutation.isPending}
                        onClick={() =>
                          updateMutation.mutate({
                            artifactId: activeArtifact.id,
                            status: "approved",
                          })
                        }
                        className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-60"
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Approve Draft
                      </button>
                    )}

                    {canMutate && activeArtifact.status !== "archived" && (
                      <button
                        type="button"
                        disabled={updateMutation.isPending}
                        onClick={() =>
                          updateMutation.mutate({
                            artifactId: activeArtifact.id,
                            status: "archived",
                          })
                        }
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs font-semibold text-slate-600 hover:bg-slate-100"
                      >
                        <Archive className="h-3.5 w-3.5" />
                        Archive
                      </button>
                    )}
                  </div>
                </div>

                <div className="mt-3 flex items-center gap-1.5 rounded-lg bg-slate-50 px-3 py-2 text-[11px] text-slate-600">
                  <Info className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                  <span>
                    Internal draft governance: approving saves an internal workspace record only
                    and does not publish to external issue trackers (Jira/GitHub).
                  </span>
                </div>
              </div>

              {/* Independent Critic Review Panel */}
              {activeArtifact.critic_review && (
                <section
                  className={`rounded-xl border p-4 ${
                    activeArtifact.critic_review.verdict === "pass"
                      ? "border-emerald-200 bg-emerald-50/50"
                      : "border-amber-200 bg-amber-50/60"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-bold text-slate-900">
                      {activeArtifact.critic_review.verdict === "pass" ? (
                        <ShieldCheck className="h-4 w-4 text-emerald-600" />
                      ) : (
                        <ShieldAlert className="h-4 w-4 text-amber-600" />
                      )}
                      Independent Critic Review (Clean Context)
                    </div>
                    <span
                      className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold uppercase ${
                        activeArtifact.critic_review.verdict === "pass"
                          ? "border-emerald-300 bg-white text-emerald-800"
                          : "border-amber-300 bg-white text-amber-800"
                      }`}
                    >
                      {activeArtifact.critic_review.verdict === "pass"
                        ? "Pass"
                        : "Needs Revision"}
                    </span>
                  </div>

                  {activeArtifact.critic_review.evidence_coverage && (
                    <p className="mt-2 text-xs text-slate-700">
                      <span className="font-semibold">Evidence Coverage:</span>{" "}
                      {activeArtifact.critic_review.evidence_coverage}
                    </p>
                  )}

                  {activeArtifact.critic_review.unsupported_claims.length > 0 && (
                    <div className="mt-2 text-xs text-rose-800">
                      <p className="font-semibold">Unsupported Claims:</p>
                      <ul className="list-disc pl-5">
                        {activeArtifact.critic_review.unsupported_claims.map((c, idx) => (
                          <li key={idx}>{c}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {activeArtifact.critic_review.contradictions_found.length > 0 && (
                    <div className="mt-2 text-xs text-amber-900">
                      <p className="font-semibold">Contradictions Found:</p>
                      <ul className="list-disc pl-5">
                        {activeArtifact.critic_review.contradictions_found.map((c, idx) => (
                          <li key={idx}>{c}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {activeArtifact.critic_review.missing_evidence.length > 0 && (
                    <div className="mt-2 text-xs text-slate-700">
                      <p className="font-semibold">Missing Evidence:</p>
                      <ul className="list-disc pl-5">
                        {activeArtifact.critic_review.missing_evidence.map((m, idx) => (
                          <li key={idx}>{m}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {activeArtifact.critic_review.revision_instructions && (
                    <p className="mt-2 text-xs text-amber-950">
                      <span className="font-semibold">Revision Guidance:</span>{" "}
                      {activeArtifact.critic_review.revision_instructions}
                    </p>
                  )}
                </section>
              )}

              {/* Draft Markdown Viewer / Inline Editor */}
              <section className="rounded-xl border border-slate-200 bg-white p-5">
                {isEditing ? (
                  <div className="space-y-3">
                    <div>
                      <label className="block text-xs font-medium text-slate-700">Title</label>
                      <input
                        type="text"
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700">
                        Markdown Content
                      </label>
                      <textarea
                        rows={16}
                        value={editMarkdown}
                        onChange={(e) => setEditMarkdown(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-slate-300 p-3 font-mono text-xs focus:border-indigo-500 focus:outline-none"
                      />
                    </div>
                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setIsEditing(false)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                      >
                        <X className="h-3.5 w-3.5" />
                        Cancel
                      </button>
                      <button
                        type="button"
                        disabled={updateMutation.isPending}
                        onClick={() =>
                          updateMutation.mutate({
                            artifactId: activeArtifact.id,
                            title: editTitle.trim(),
                            content_markdown: editMarkdown,
                          })
                        }
                        className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                      >
                        <Save className="h-3.5 w-3.5" />
                        Save Draft
                      </button>
                    </div>
                  </div>
                ) : (
                  <pre className="max-h-[540px] overflow-y-auto whitespace-pre-wrap font-sans text-sm leading-relaxed text-slate-800">
                    {activeArtifact.content_markdown}
                  </pre>
                )}
              </section>

              {/* Evidence Refs & Assumptions */}
              <div className="grid gap-4 sm:grid-cols-2">
                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                    Linked Evidence References ({activeArtifact.evidence_refs.length})
                  </h3>
                  {activeArtifact.evidence_refs.length === 0 ? (
                    <p className="mt-2 text-xs text-slate-500">No evidence refs linked.</p>
                  ) : (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {activeArtifact.evidence_refs.map((ref) => (
                        <span
                          key={ref}
                          className="rounded border border-indigo-100 bg-indigo-50 px-2 py-0.5 font-mono text-[11px] text-indigo-700"
                        >
                          {ref}
                        </span>
                      ))}
                    </div>
                  )}
                </section>

                <section className="rounded-xl border border-slate-200 bg-white p-4">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                    Assumptions &amp; Risks ({activeArtifact.assumptions.length})
                  </h3>
                  {activeArtifact.assumptions.length === 0 ? (
                    <p className="mt-2 text-xs text-slate-500">None recorded.</p>
                  ) : (
                    <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-slate-700">
                      {activeArtifact.assumptions.map((a, idx) => (
                        <li key={idx}>{a}</li>
                      ))}
                    </ul>
                  )}
                </section>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
