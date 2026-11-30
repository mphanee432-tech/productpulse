"use client";

import { ShieldCheck } from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import { useWorkspace } from "@/components/workspace-shell";

export default function WorkspaceSettingsPage() {
  const { session } = useAuth();
  const { workspaceId, workspace } = useWorkspace();

  const isSynthetic = workspace?.workspace_type === "synthetic";

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Workspace Settings</h1>
        <p className="text-sm text-slate-500">
          Workspace identity, provenance classification, and active RBAC session metadata.
        </p>
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-xs">
        <dl className="grid gap-5 sm:grid-cols-2">
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Workspace Name
            </dt>
            <dd className="mt-1 text-sm font-semibold text-slate-900">
              {workspace?.name ?? "Loading..."}
            </dd>
          </div>

          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Workspace ID
            </dt>
            <dd className="mt-1 font-mono text-xs text-slate-700">{workspaceId}</dd>
          </div>

          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Data Provenance Type
            </dt>
            <dd className="mt-1">
              <span
                className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                  isSynthetic
                    ? "bg-amber-100 text-amber-800"
                    : "bg-emerald-100 text-emerald-800"
                }`}
              >
                {isSynthetic ? "Synthetic" : "Real-World"}
              </span>
            </dd>
          </div>

          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Your RBAC Role
            </dt>
            <dd className="mt-1 inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-2.5 py-0.5 font-mono text-xs font-semibold text-indigo-700">
              <ShieldCheck className="h-3.5 w-3.5" />
              {workspace?.role ?? "member"}
            </dd>
          </div>

          <div className="sm:col-span-2">
            <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Signed-In Account
            </dt>
            <dd className="mt-1 text-sm text-slate-800">
              {session?.user.email ?? session?.user.id ?? "Unknown"}
            </dd>
          </div>
        </dl>
      </div>
    </div>
  );
}
