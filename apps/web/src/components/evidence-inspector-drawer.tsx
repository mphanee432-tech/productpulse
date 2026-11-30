"use client";

import { BarChart3, ExternalLink, Info, MessageSquareText, X } from "lucide-react";
import type { EvidenceItem, RetrievedEvidence } from "@/lib/api";

export type InspectedEvidence =
  | { kind: "analytics"; item: EvidenceItem }
  | { kind: "feedback"; item: RetrievedEvidence }
  | { kind: "unknown"; evidenceId: string };

interface EvidenceInspectorDrawerProps {
  evidence: InspectedEvidence | null;
  onClose: () => void;
}

function provenanceBadge(provenance: string) {
  if (provenance === "real_world") {
    return (
      <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
        Real-World
      </span>
    );
  }
  if (provenance === "customer_uploaded") {
    return (
      <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700">
        Customer Uploaded
      </span>
    );
  }
  return (
    <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700">
      Synthetic
    </span>
  );
}

export function EvidenceInspectorDrawer({ evidence, onClose }: EvidenceInspectorDrawerProps) {
  if (!evidence) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-slate-900/40 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="Evidence Inspector"
      onClick={onClose}
    >
      <div
        className="flex h-full w-full max-w-md flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div className="flex items-center gap-2">
            {evidence.kind === "analytics" ? (
              <BarChart3 className="h-4 w-4 text-indigo-600" />
            ) : (
              <MessageSquareText className="h-4 w-4 text-emerald-600" />
            )}
            <h2 className="text-sm font-semibold text-slate-900">Evidence Inspector</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close evidence inspector"
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4 text-xs">
          {evidence.kind === "unknown" && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-900">
              <p className="font-semibold">Citation Reference: {evidence.evidenceId}</p>
              <p className="mt-1">
                No matching quantitative or qualitative evidence payload was attached for this ID
                in the persisted run.
              </p>
            </div>
          )}

          {evidence.kind === "analytics" && (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded bg-indigo-50 px-2 py-0.5 font-mono text-[11px] font-semibold text-indigo-700">
                  {evidence.item.evidence_id}
                </span>
                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700">
                  product_analytics
                </span>
                {provenanceBadge(evidence.item.provenance)}
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3.5">
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                  {evidence.item.metric}
                </p>
                <p className="mt-1 text-2xl font-bold text-slate-900">
                  {evidence.item.unit === "percent"
                    ? `${evidence.item.value.toFixed(2)}%`
                    : evidence.item.unit === "usd"
                      ? `$${evidence.item.value.toLocaleString()}`
                      : evidence.item.value.toLocaleString()}
                </p>
                <dl className="mt-3 grid grid-cols-2 gap-2 text-[11px] text-slate-600">
                  <div>
                    <dt className="font-semibold text-slate-700">Period</dt>
                    <dd>{evidence.item.period ?? "All"}</dd>
                  </div>
                  <div>
                    <dt className="font-semibold text-slate-700">Segment</dt>
                    <dd>{evidence.item.segment ?? "All"}</dd>
                  </div>
                  <div>
                    <dt className="font-semibold text-slate-700">Sample Size</dt>
                    <dd>{evidence.item.sample_size ?? "N/A"}</dd>
                  </div>
                  <div>
                    <dt className="font-semibold text-slate-700">Dataset Version</dt>
                    <dd className="font-mono">{evidence.item.dataset_version}</dd>
                  </div>
                </dl>
              </div>

              <div>
                <p className="font-semibold text-slate-700">Source Reference</p>
                <p className="mt-1 break-all rounded bg-slate-100 px-2.5 py-1.5 font-mono text-[11px] text-slate-700">
                  {evidence.item.source_ref}
                </p>
              </div>

              {evidence.item.limitations.length > 0 && (
                <div className="rounded-lg border border-sky-200 bg-sky-50/70 p-3 text-sky-900">
                  <div className="flex items-center gap-1.5 font-semibold">
                    <Info className="h-3.5 w-3.5 text-sky-600" />
                    Limitations
                  </div>
                  <ul className="mt-1.5 space-y-1">
                    {evidence.item.limitations.map((lim, idx) => (
                      <li key={`lim-a-${idx}`}>• {lim}</li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}

          {evidence.kind === "feedback" && (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded bg-emerald-50 px-2 py-0.5 font-mono text-[11px] font-semibold text-emerald-700">
                  {evidence.item.ticket_id}
                </span>
                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700">
                  customer_feedback
                </span>
                {provenanceBadge(evidence.item.provenance)}
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3.5">
                <h3 className="text-sm font-semibold text-slate-900">{evidence.item.subject}</h3>
                <p className="mt-2 whitespace-pre-wrap leading-relaxed text-slate-700">
                  {evidence.item.excerpt}
                </p>
                <dl className="mt-3 grid grid-cols-2 gap-2 border-t border-slate-200 pt-2.5 text-[11px] text-slate-600">
                  <div>
                    <dt className="font-semibold text-slate-700">Category</dt>
                    <dd>{evidence.item.category}</dd>
                  </div>
                  <div>
                    <dt className="font-semibold text-slate-700">Segment</dt>
                    <dd>{evidence.item.segment}</dd>
                  </div>
                  <div>
                    <dt className="font-semibold text-slate-700">RRF Score</dt>
                    <dd className="font-mono">{evidence.item.rrf_score.toFixed(4)}</dd>
                  </div>
                  <div>
                    <dt className="font-semibold text-slate-700">Dataset Version</dt>
                    <dd className="font-mono">{evidence.item.dataset_version}</dd>
                  </div>
                </dl>
              </div>

              <div>
                <p className="font-semibold text-slate-700">Source Reference</p>
                <p className="mt-1 break-all rounded bg-slate-100 px-2.5 py-1.5 font-mono text-[11px] text-slate-700">
                  {evidence.item.source_ref}
                </p>
              </div>

              {evidence.item.source_url && (
                <a
                  href={evidence.item.source_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 font-semibold text-indigo-700 hover:bg-indigo-100"
                >
                  Open External Source <ExternalLink className="h-3.5 w-3.5" />
                </a>
              )}

              {evidence.item.limitations.length > 0 && (
                <div className="rounded-lg border border-sky-200 bg-sky-50/70 p-3 text-sky-900">
                  <div className="flex items-center gap-1.5 font-semibold">
                    <Info className="h-3.5 w-3.5 text-sky-600" />
                    Limitations
                  </div>
                  <ul className="mt-1.5 space-y-1">
                    {evidence.item.limitations.map((lim, idx) => (
                      <li key={`lim-f-${idx}`}>• {lim}</li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
