"use client";

import { MessageSquareText } from "lucide-react";
import { useWorkspace } from "@/components/workspace-shell";

export default function WorkspaceCustomersPage() {
  const { workspace, workspaceId } = useWorkspace();

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Customer Intelligence</h1>
        <p className="text-sm text-slate-500">
          Explore support tickets, themes, and customer feedback for{" "}
          <span className="font-medium text-slate-700">{workspace?.name ?? workspaceId}</span>.
        </p>
      </div>
      <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
        <MessageSquareText className="mx-auto h-8 w-8 text-slate-400" />
        <p className="mt-3 text-sm font-semibold text-slate-900">
          Customer Intelligence Explorer (V1 Slice 2)
        </p>
        <p className="mt-1 text-xs text-slate-500">
          Scoped to workspace <code className="font-mono">{workspaceId.slice(0, 8)}...</code>.
        </p>
      </div>
    </div>
  );
}
