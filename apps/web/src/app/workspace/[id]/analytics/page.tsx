"use client";

import { TrendingUp } from "lucide-react";
import { useWorkspace } from "@/components/workspace-shell";

export default function WorkspaceAnalyticsPage() {
  const { workspace, workspaceId } = useWorkspace();

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Product Analytics</h1>
        <p className="text-sm text-slate-500">
          Governed MRR, churn, retention cohorts, and segment analytics for{" "}
          <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
        </p>
      </div>
      <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
        <TrendingUp className="mx-auto h-8 w-8 text-slate-400" />
        <p className="mt-3 text-sm font-semibold text-slate-900">
          Product Analytics Dashboard (V1 Slice 2)
        </p>
        <p className="mt-1 text-xs text-slate-500">
          Scoped to workspace <code className="font-mono">{workspaceId.slice(0, 8)}...</code>.
        </p>
      </div>
    </div>
  );
}
