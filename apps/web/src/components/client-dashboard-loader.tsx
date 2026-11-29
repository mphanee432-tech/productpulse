"use client";

import dynamic from "next/dynamic";

const DashboardShell = dynamic(
  () => import("@/components/dashboard-shell").then((mod) => mod.DashboardShell),
  {
    ssr: false,
    loading: () => (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        Loading ProductPulse AI workspace...
      </div>
    ),
  },
);

export function ClientDashboardLoader() {
  return <DashboardShell />;
}
