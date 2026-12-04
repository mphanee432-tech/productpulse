"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Database,
  Download,
  FileSpreadsheet,
  GitBranch,
  Loader2,
  Lock,
  RefreshCw,
  Upload,
} from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";
import {
  type CsvUploadFormat,
  type DataProvenance,
  type IngestionJobRecord,
  type IngestionJobStatus,
  type IngestionRunResponse,
  fetchDataSources,
  fetchIngestionJobs,
  syncGitHubSource,
  uploadCsvSource,
} from "@/lib/api";

const SAMPLE_CSV_CONTENT = [
  "external_id,title,body,category,customer_segment,sentiment,source_url",
  'fb-101,"SSO login timeout on Okta","Enterprise users experience 403 timeout during Okta SAML callback after 15 minutes.",auth,enterprise,negative,https://example.com/tickets/101',
  'fb-102,"Slow retention chart export","Exporting 90-day retention CSV takes over 25 seconds for large workspaces.",performance,enterprise,negative,https://example.com/tickets/102',
  'fb-103,"Love the investigation timeline","The new live SSE evidence timeline makes weekly product reviews much faster.",ux,mid_market,positive,https://example.com/tickets/103',
].join("\n");

const SAMPLE_GITHUB_CSV_CONTENT = [
  "Number,Title,Body,State,Author,Labels,Created,URL,Repository",
  '142,"Checkout webhook retries stall after timeout","Retries stop after first 504 response from billing gateway.",open,octocat,"bug, performance",2026-03-01T10:15:00Z,https://github.com/acme/web/issues/142,acme/web',
  '143,"Support dark mode toggle on billing page","",closed,devuser,"enhancement, ux",2026-03-02T14:30:00Z,https://github.com/acme/web/issues/143,acme/web',
].join("\n");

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

function jobStatusBadge(status: IngestionJobStatus) {
  if (status === "COMPLETED") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">
        <CheckCircle2 className="h-3 w-3" /> COMPLETED
      </span>
    );
  }
  if (status === "PARTIAL") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-700">
        <AlertTriangle className="h-3 w-3" /> PARTIAL
      </span>
    );
  }
  if (status === "RUNNING") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-[11px] font-semibold text-sky-700">
        <Loader2 className="h-3 w-3 animate-spin" /> RUNNING
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-[11px] font-semibold text-rose-700">
      <AlertTriangle className="h-3 w-3" /> FAILED
    </span>
  );
}

function formatDateTime(iso: string | null): string {
  if (!iso) return "Never";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString();
}

function JobResultBanner({
  result,
  title,
}: {
  result: IngestionRunResponse;
  title: string;
}) {
  const { job } = result;
  const isFailure = job.status === "FAILED";
  const isPartial = job.status === "PARTIAL" || job.errors.length > 0;
  const toneClass = isFailure
    ? "border-rose-200 bg-rose-50 text-rose-900"
    : isPartial
      ? "border-amber-200 bg-amber-50 text-amber-900"
      : "border-emerald-200 bg-emerald-50 text-emerald-900";

  return (
    <div className={`mt-4 rounded-lg border p-3 text-xs ${toneClass}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-semibold">{title}</span>
        {jobStatusBadge(job.status)}
      </div>
      <div className="mt-2 flex flex-wrap gap-3 font-medium">
        <span>Imported: {job.imported_count}</span>
        <span>Duplicates skipped: {job.duplicate_count}</span>
        <span>Rejected: {job.rejected_count}</span>
      </div>
      {job.errors.length > 0 && (
        <ul className="mt-2 space-y-1 border-t border-black/10 pt-2">
          {job.errors.slice(0, 8).map((err, idx) => (
            <li key={`${err.field}-${err.row_number ?? "job"}-${idx}`}>
              <span className="font-mono font-semibold">
                {err.row_number ? `Row ${err.row_number}` : "Job"} [{err.field}]:
              </span>{" "}
              {err.message}
            </li>
          ))}
          {job.errors.length > 8 && (
            <li className="italic">
              +{job.errors.length - 8} more error(s) — inspect the Ingestion History table below.
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

export default function WorkspaceSourcesPage() {
  const { accessToken } = useAuth();
  const { workspace, workspaceId } = useWorkspace();
  const queryClient = useQueryClient();

  const [csvSourceName, setCsvSourceName] = useState("Customer Feedback CSV");
  const [csvFormat, setCsvFormat] = useState<CsvUploadFormat>("standard");
  const [csvRepository, setCsvRepository] = useState("");
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [csvResult, setCsvResult] = useState<IngestionRunResponse | null>(null);

  const [githubRepo, setGithubRepo] = useState("PostHog/posthog");
  const [githubLimit, setGithubLimit] = useState<number>(25);
  const [githubResult, setGithubResult] = useState<IngestionRunResponse | null>(null);

  const [expandedJobId, setExpandedJobId] = useState<string | null>(null);

  const role = workspace?.role ?? "viewer";
  const canUploadCsv = role === "admin" || role === "pm" || role === "analyst";
  const canConfigureGitHub = role === "admin";

  const sourcesQuery = useQuery({
    queryKey: ["sources", workspaceId],
    queryFn: () => fetchDataSources(workspaceId, accessToken!),
    enabled: Boolean(accessToken && workspaceId),
  });

  const ingestionsQuery = useQuery({
    queryKey: ["ingestions", workspaceId],
    queryFn: () => fetchIngestionJobs(workspaceId, accessToken!),
    enabled: Boolean(accessToken && workspaceId),
  });

  const csvMutation = useMutation({
    mutationFn: () => {
      if (!accessToken) throw new Error("Sign in required.");
      if (!csvFile) throw new Error("Select a .csv file to upload.");
      return uploadCsvSource(workspaceId, accessToken, csvSourceName.trim(), csvFile, {
        csvFormat,
        repository: csvFormat === "github_issues" ? csvRepository.trim() || undefined : undefined,
      });
    },
    onSuccess: (data) => {
      setCsvResult(data);
      setCsvFile(null);
      queryClient.invalidateQueries({ queryKey: ["sources", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["ingestions", workspaceId] });
    },
  });

  const githubMutation = useMutation({
    mutationFn: () => {
      if (!accessToken) throw new Error("Sign in required.");
      return syncGitHubSource(workspaceId, accessToken, githubRepo.trim(), githubLimit);
    },
    onSuccess: (data) => {
      setGithubResult(data);
      queryClient.invalidateQueries({ queryKey: ["sources", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["ingestions", workspaceId] });
    },
  });

  function handleDownloadSampleCsv() {
    const content =
      csvFormat === "github_issues" ? SAMPLE_GITHUB_CSV_CONTENT : SAMPLE_CSV_CONTENT;
    const filename =
      csvFormat === "github_issues"
        ? "productpulse_sample_github_issues.csv"
        : "productpulse_sample_feedback.csv";
    const blob = new Blob([content], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
  }

  const sources = sourcesQuery.data?.sources ?? [];
  const jobs = ingestionsQuery.data?.jobs ?? [];
  const sourceNameById = new Map(sources.map((s) => [s.id, s.name]));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Data Sources & Ingestion</h1>
          <p className="text-sm text-slate-500">
            Ingest bounded customer feedback CSVs or public GitHub issues into{" "}
            <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>{" "}
            for Hybrid RAG investigations.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            sourcesQuery.refetch();
            ingestionsQuery.refetch();
          }}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {/* Ingestion Forms */}
      <div className="grid gap-5 lg:grid-cols-2">
        {/* CSV Feedback Upload Card */}
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className="rounded-lg bg-indigo-50 p-2 text-indigo-600">
                <FileSpreadsheet className="h-5 w-5" />
              </div>
              <div>
                <h2 className="text-sm font-semibold text-slate-900">CSV Feedback Upload</h2>
                <p className="text-xs text-slate-500">
                  {csvFormat === "github_issues" ? (
                    <>
                      UTF-8 CSV (max 1 MB, 500 rows). Required: <code>Number</code> (or GitHub{" "}
                      <code>URL</code>), <code>Title</code>, <code>Created</code> (plus{" "}
                      <code>Repository</code>, GitHub <code>URL</code>, or repository below).
                      Title-only rows supported.
                    </>
                  ) : (
                    <>
                      UTF-8 CSV (max 1 MB, 500 rows). Required columns: <code>title</code>,{" "}
                      <code>body</code>.
                    </>
                  )}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={handleDownloadSampleCsv}
              className="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <Download className="h-3.5 w-3.5" />
              Sample CSV
            </button>
          </div>

          {!canUploadCsv ? (
            <div className="mt-4 flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
              <Lock className="h-4 w-4 shrink-0 text-slate-400" />
              <span>
                Read-only access (<strong>{role}</strong>). Uploading CSV feedback requires{" "}
                <strong>Admin</strong>, <strong>PM</strong>, or <strong>Analyst</strong> role.
              </span>
            </div>
          ) : (
            <form
              className="mt-4 space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                setCsvResult(null);
                csvMutation.mutate();
              }}
            >
              <div>
                <label className="block text-xs font-medium text-slate-700">CSV Format</label>
                <div
                  role="group"
                  aria-label="CSV upload format"
                  className="mt-1 grid grid-cols-2 gap-2"
                >
                  <button
                    type="button"
                    onClick={() => setCsvFormat("standard")}
                    className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${csvFormat === "standard"
                        ? "border-indigo-600 bg-indigo-50 text-indigo-700"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                      }`}
                  >
                    Standard Feedback CSV
                  </button>
                  <button
                    type="button"
                    onClick={() => setCsvFormat("github_issues")}
                    className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${csvFormat === "github_issues"
                        ? "border-indigo-600 bg-indigo-50 text-indigo-700"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                      }`}
                  >
                    GitHub Issues CSV
                  </button>
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-700">Source Name</label>
                <input
                  type="text"
                  required
                  minLength={2}
                  maxLength={100}
                  value={csvSourceName}
                  onChange={(e) => setCsvSourceName(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none"
                  placeholder={
                    csvFormat === "github_issues"
                      ? "e.g., GitHub Issues Export (acme/web)"
                      : "e.g., Q4 Enterprise Support Export"
                  }
                />
              </div>

              {csvFormat === "github_issues" && (
                <div>
                  <label className="block text-xs font-medium text-slate-700">
                    Repository <span className="font-normal text-slate-400">(optional owner/repo)</span>
                  </label>
                  <input
                    type="text"
                    value={csvRepository}
                    onChange={(e) => setCsvRepository(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none"
                    placeholder="e.g., owner/repo"
                  />
                  <p className="mt-1 text-[11px] text-slate-500">
                    Used to scope issue IDs when CSV rows omit <code>Repository</code> and a GitHub{" "}
                    <code>URL</code>.
                  </p>
                </div>
              )}

              <div>
                <label className="block text-xs font-medium text-slate-700">CSV File</label>
                <input
                  type="file"
                  accept=".csv,text/csv"
                  onChange={(e) => setCsvFile(e.target.files?.[0] ?? null)}
                  className="mt-1 block w-full text-xs text-slate-600 file:mr-3 file:rounded-md file:border-0 file:bg-indigo-50 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-indigo-700 hover:file:bg-indigo-100"
                />
              </div>

              <button
                type="submit"
                disabled={csvMutation.isPending || !csvFile || csvSourceName.trim().length < 2}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {csvMutation.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Upload className="h-3.5 w-3.5" />
                )}
                {csvMutation.isPending ? "Uploading & Indexing..." : "Upload CSV"}
              </button>
            </form>
          )}

          {csvMutation.isError && (
            <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
              {csvMutation.error instanceof Error
                ? csvMutation.error.message
                : "CSV upload failed."}
            </div>
          )}

          {csvResult && <JobResultBanner result={csvResult} title="CSV Ingestion Complete" />}
        </section>

        {/* Public GitHub Issues Sync Card */}
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="flex items-center gap-2.5">
            <div className="rounded-lg bg-emerald-50 p-2 text-emerald-600">
              <GitBranch className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-900">Public GitHub Issues Sync</h2>
              <p className="text-xs text-slate-500">
                Imports non-PR issues from <code>api.github.com</code> (max 50/sync) tagged as{" "}
                <strong>Real-World</strong> evidence.
              </p>
            </div>
          </div>

          {!canConfigureGitHub ? (
            <div className="mt-4 flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
              <Lock className="h-4 w-4 shrink-0 text-slate-400" />
              <span>
                Read-only access (<strong>{role}</strong>). Configuring external integrations
                requires the workspace <strong>Admin</strong> role (PRD §18.1).
              </span>
            </div>
          ) : (
            <form
              className="mt-4 space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                setGithubResult(null);
                githubMutation.mutate();
              }}
            >
              <div className="grid gap-3 sm:grid-cols-3">
                <div className="sm:col-span-2">
                  <label className="block text-xs font-medium text-slate-700">
                    Public Repository (<code>owner/repo</code>)
                  </label>
                  <input
                    type="text"
                    required
                    value={githubRepo}
                    onChange={(e) => setGithubRepo(e.target.value)}
                    placeholder="PostHog/posthog"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-900 focus:border-emerald-500 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-700">Issue Limit</label>
                  <select
                    value={githubLimit}
                    onChange={(e) => setGithubLimit(Number(e.target.value))}
                    className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm text-slate-900 focus:border-emerald-500 focus:outline-none"
                  >
                    <option value={10}>10 issues</option>
                    <option value={25}>25 issues</option>
                    <option value={50}>50 issues</option>
                  </select>
                </div>
              </div>

              <button
                type="submit"
                disabled={githubMutation.isPending || githubRepo.trim().length < 3}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {githubMutation.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <GitBranch className="h-3.5 w-3.5" />
                )}
                {githubMutation.isPending ? "Syncing GitHub Issues..." : "Sync GitHub Issues"}
              </button>
            </form>
          )}

          {githubMutation.isError && (
            <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
              {githubMutation.error instanceof Error
                ? githubMutation.error.message
                : "GitHub sync failed."}
            </div>
          )}

          {githubResult && <JobResultBanner result={githubResult} title="GitHub Sync Complete" />}
        </section>
      </div>

      {/* Connected Data Sources Table */}
      <section className="rounded-xl border border-slate-200 bg-white shadow-xs">
        <div className="border-b border-slate-200 px-5 py-3.5">
          <h2 className="text-sm font-semibold text-slate-900">
            Connected Data Sources ({sources.length})
          </h2>
        </div>

        {sourcesQuery.isLoading ? (
          <div className="flex items-center justify-center gap-2 p-8 text-xs text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading data sources...
          </div>
        ) : sources.length === 0 ? (
          <div className="p-8 text-center">
            <Database className="mx-auto h-7 w-7 text-slate-300" />
            <p className="mt-2 text-sm font-medium text-slate-700">No data sources yet</p>
            <p className="mt-1 text-xs text-slate-500">
              Upload a CSV feedback export or sync a public GitHub repository above to index
              searchable evidence.
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-5 py-2.5 font-medium">Source Name</th>
                  <th className="px-4 py-2.5 font-medium">Type</th>
                  <th className="px-4 py-2.5 font-medium">Provenance</th>
                  <th className="px-4 py-2.5 font-medium">Latest Status</th>
                  <th className="px-4 py-2.5 font-medium">Last Synced</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-slate-700">
                {sources.map((src) => (
                  <tr key={src.id} className="hover:bg-slate-50/70">
                    <td className="px-5 py-3 font-medium text-slate-900">{src.name}</td>
                    <td className="px-4 py-3 font-mono text-[11px] text-slate-600">
                      {src.source_type}
                    </td>
                    <td className="px-4 py-3">{provenanceBadge(src.provenance)}</td>
                    <td className="px-4 py-3">
                      {src.latest_job ? jobStatusBadge(src.latest_job.status) : "—"}
                    </td>
                    <td className="px-4 py-3 text-slate-500">
                      {formatDateTime(src.last_synced_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Ingestion Job History Table */}
      <section className="rounded-xl border border-slate-200 bg-white shadow-xs">
        <div className="border-b border-slate-200 px-5 py-3.5">
          <h2 className="text-sm font-semibold text-slate-900">
            Ingestion Job History ({jobs.length})
          </h2>
        </div>

        {ingestionsQuery.isLoading ? (
          <div className="flex items-center justify-center gap-2 p-8 text-xs text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading ingestion jobs...
          </div>
        ) : jobs.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-500">
            No ingestion jobs have run in this workspace yet.
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            {jobs.map((job: IngestionJobRecord) => {
              const isExpanded = expandedJobId === job.id;
              return (
                <div key={job.id} className="px-5 py-3 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex flex-wrap items-center gap-2.5">
                      {jobStatusBadge(job.status)}
                      <span className="font-medium text-slate-900">
                        {sourceNameById.get(job.source_id) ?? job.source_id.slice(0, 8)}
                      </span>
                      <span className="text-slate-400">•</span>
                      <span className="text-slate-600">
                        Imported <strong>{job.imported_count}</strong> · Duplicates{" "}
                        <strong>{job.duplicate_count}</strong> · Rejected{" "}
                        <strong>{job.rejected_count}</strong>
                      </span>
                    </div>
                    <div className="flex items-center gap-3">
                      <span className="text-slate-400">{formatDateTime(job.started_at)}</span>
                      {job.errors.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setExpandedJobId(isExpanded ? null : job.id)}
                          className="inline-flex items-center gap-1 rounded border border-amber-200 bg-amber-50 px-2 py-0.5 font-medium text-amber-800 hover:bg-amber-100"
                        >
                          {job.errors.length} note(s)
                          {isExpanded ? (
                            <ChevronUp className="h-3 w-3" />
                          ) : (
                            <ChevronDown className="h-3 w-3" />
                          )}
                        </button>
                      )}
                    </div>
                  </div>
                  {isExpanded && job.errors.length > 0 && (
                    <ul className="mt-2.5 space-y-1 rounded-lg border border-slate-200 bg-slate-50 p-3 text-[11px] text-slate-700">
                      {job.errors.map((err, idx) => (
                        <li key={`${job.id}-err-${idx}`}>
                          <span className="font-mono font-semibold text-slate-900">
                            {err.row_number ? `Row ${err.row_number}` : "Job"} [{err.field}]:
                          </span>{" "}
                          {err.message}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
