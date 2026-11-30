"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Database, Loader2, LogOut, Plus, Sparkles } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { SignInScreen, useAuth } from "@/components/auth-provider";
import {
  createWorkspace,
  fetchWorkspaces,
  seedDemoWorkspace,
  type WorkspaceType,
} from "@/lib/api";

export function RootWorkspaceRedirect() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { session, accessToken, authLoading, signOut } = useAuth();
  const [nameInput, setNameInput] = useState<string>("");
  const [workspaceType, setWorkspaceType] = useState<WorkspaceType>("real_world");

  const workspacesQuery = useQuery({
    queryKey: ["workspaces", session?.user.id ?? "anon"],
    queryFn: ({ signal }) => fetchWorkspaces(accessToken, signal),
    enabled: Boolean(accessToken),
  });

  const workspaces = workspacesQuery.data?.workspaces ?? [];

  useEffect(() => {
    if (workspaces.length > 0) {
      router.replace(`/workspace/${workspaces[0].id}/overview`);
    }
  }, [router, workspaces]);

  const seedMutation = useMutation({
    mutationFn: () => seedDemoWorkspace(accessToken),
    onSuccess: (data) => {
      queryClient.clear();
      router.replace(`/workspace/${data.workspace_id}/overview`);
    },
  });

  const createMutation = useMutation({
    mutationFn: () =>
      createWorkspace({ name: nameInput.trim(), workspace_type: workspaceType }, accessToken),
    onSuccess: (ws) => {
      queryClient.clear();
      router.replace(`/workspace/${ws.id}/overview`);
    },
  });

  function handleCreateSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (nameInput.trim().length < 2) {
      return;
    }
    createMutation.mutate();
  }

  if (authLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
        Checking Supabase session...
      </div>
    );
  }

  if (!session) {
    return <SignInScreen />;
  }

  if (workspacesQuery.isLoading || workspaces.length > 0) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-600" />
        Loading your authorized workspaces...
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-slate-50 px-4 py-10">
      <div className="w-full max-w-xl space-y-6 rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 text-white">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-lg font-semibold text-slate-900">Welcome to ProductPulse AI</h1>
              <p className="text-xs text-slate-500">
                Signed in as {session.user.email ?? session.user.id.slice(0, 8)}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => void signOut()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-100"
          >
            <LogOut className="h-3.5 w-3.5" />
            Sign Out
          </button>
        </div>

        {workspacesQuery.isError && (
          <div className="flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{workspacesQuery.error.message}</span>
          </div>
        )}

        <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-4">
          <p className="text-sm font-semibold text-amber-900">Quick Start: Synthetic Demo</p>
          <p className="mt-1 text-xs text-amber-800">
            Seed the deterministic TaskFlow SaaS demo workspace (Scenario S01) and enroll as admin.
          </p>
          <button
            type="button"
            onClick={() => seedMutation.mutate()}
            disabled={seedMutation.isPending}
            className="mt-3 inline-flex items-center gap-2 rounded-lg bg-amber-600 px-4 py-2 text-xs font-semibold text-white hover:bg-amber-700 disabled:opacity-60"
          >
            {seedMutation.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Database className="h-3.5 w-3.5" />
            )}
            {seedMutation.isPending ? "Seeding TaskFlow..." : "Seed TaskFlow Demo Workspace"}
          </button>
          {seedMutation.isError && (
            <p className="mt-2 text-xs text-rose-700">{seedMutation.error.message}</p>
          )}
        </div>

        <form onSubmit={handleCreateSubmit} className="space-y-3 border-t border-slate-200 pt-5">
          <p className="text-sm font-semibold text-slate-900">Or Create a New Workspace</p>
          <div className="grid gap-3 sm:grid-cols-3">
            <input
              type="text"
              required
              minLength={2}
              maxLength={80}
              value={nameInput}
              onChange={(e) => setNameInput(e.target.value)}
              placeholder="e.g., PostHog OSS"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none sm:col-span-2"
            />
            <select
              value={workspaceType}
              onChange={(e) => setWorkspaceType(e.target.value as WorkspaceType)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none"
            >
              <option value="real_world">Real-World</option>
              <option value="synthetic">Synthetic</option>
            </select>
          </div>
          <button
            type="submit"
            disabled={createMutation.isPending || nameInput.trim().length < 2}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
          >
            {createMutation.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Plus className="h-3.5 w-3.5" />
            )}
            Create Workspace
          </button>
          {createMutation.isError && (
            <p className="text-xs text-rose-700">{createMutation.error.message}</p>
          )}
        </form>
      </div>
    </div>
  );
}
