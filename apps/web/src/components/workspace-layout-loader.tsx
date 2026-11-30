"use client";

import dynamic from "next/dynamic";
import type { ReactNode } from "react";

const WorkspaceShell = dynamic(
  () => import("@/components/workspace-shell").then((mod) => mod.WorkspaceShell),
  {
    ssr: false,
    loading: () => (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        Loading ProductPulse AI workspace...
      </div>
    ),
  },
);

export function WorkspaceLayoutLoader({
  workspaceId,
  children,
}: {
  workspaceId: string;
  children: ReactNode;
}) {
  return <WorkspaceShell workspaceId={workspaceId}>{children}</WorkspaceShell>;
}
