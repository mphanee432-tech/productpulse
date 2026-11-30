"use client";

import { Database } from "lucide-react";
import { useWorkspace } from "@/components/workspace-shell";

export default function WorkspaceSourcesPage() {
  const { workspace, workspaceId } = useWorkspace();

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Data Sources</h1>
        <p className="text-sm text-slate-500">
          Manage CSV uploads and GitHub issue connectors for{" "}
          <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
        </p>
      </div>
      <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
        <Database className="mx-auto h-8 w-8 text-slate-400" />
        <p className="mt-3 text-sm font-semibold text-slate-900">
          V1-S1B Data Ingestion (CSV + PostHog GitHub Issues) Coming Next
        </p>
        <p className="mt-1 text-xs text-slate-500">
          Workspace context <code className="font-mono">{workspaceId.slice(0, 8)}...</code> is
          active and RLS-isolated.
        </p>
      </div>
    </div>
  );
}
