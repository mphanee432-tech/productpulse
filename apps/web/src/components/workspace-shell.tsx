"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Check,
  CheckCircle2,
  ChevronDown,
  ClipboardCheck,
  Database,
  FileText,
  Globe,
  Layers,
  Lightbulb,
  Loader2,
  LogOut,
  MessageSquareText,
  Plus,
  RefreshCw,
  Search,
  Settings,
  Sparkles,
  TrendingUp,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  createContext,
  useContext,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { SignInScreen, useAuth } from "@/components/auth-provider";
import {
  createWorkspace,
  fetchWorkspaceDetail,
  fetchWorkspaces,
  seedDemoWorkspace,
  type WorkspaceSummary,
  type WorkspaceType,
} from "@/lib/api";

interface WorkspaceContextValue {
  workspaceId: string;
  workspace: WorkspaceSummary | null;
  workspaces: WorkspaceSummary[];
  isLoading: boolean;
  switchWorkspace: (nextWorkspaceId: string) => void;
  openCreateModal: () => void;
}

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

export function useWorkspace(): WorkspaceContextValue {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error("useWorkspace must be used inside WorkspaceShell.");
  }
  return ctx;
}

interface WorkspaceShellProps {
  workspaceId: string;
  children: ReactNode;
}

export function WorkspaceShell({ workspaceId, children }: WorkspaceShellProps) {
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();
  const { session, accessToken, authLoading, signOut } = useAuth();

  const [switcherOpen, setSwitcherOpen] = useState<boolean>(false);
  const [createModalOpen, setCreateModalOpen] = useState<boolean>(false);
  const [newName, setNewName] = useState<string>("");
  const [newType, setNewType] = useState<WorkspaceType>("real_world");

  const workspacesQuery = useQuery({
    queryKey: ["workspaces", session?.user.id ?? "anon"],
    queryFn: ({ signal }) => fetchWorkspaces(accessToken, signal),
    enabled: Boolean(accessToken),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const detailQuery = useQuery({
    queryKey: ["workspace-detail", workspaceId],
    queryFn: ({ signal }) => fetchWorkspaceDetail(workspaceId, accessToken, signal),
    enabled: Boolean(accessToken && workspaceId),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const createMutation = useMutation({
    mutationFn: () =>
      createWorkspace({ name: newName.trim(), workspace_type: newType }, accessToken),
    onSuccess: (created) => {
      setNewName("");
      setCreateModalOpen(false);
      // Strict cache isolation before switching to the newly created workspace
      queryClient.removeQueries();
      router.push(`/workspace/${created.id}/overview`);
    },
  });

  const seedMutation = useMutation({
    mutationFn: () => seedDemoWorkspace(accessToken),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["workspace-metrics", workspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["workspaces", session?.user.id ?? "anon"] });
    },
  });

  function switchWorkspace(nextWorkspaceId: string) {
    setSwitcherOpen(false);
    if (nextWorkspaceId === workspaceId) {
      return;
    }
    // FR-003 / PRD §10.1: Clear cached workspace queries so zero stale data bleeds across tenants
    queryClient.removeQueries();
    router.push(`/workspace/${nextWorkspaceId}/overview`);
  }

  function handleCreateSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (newName.trim().length < 2) {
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

  const workspaces = workspacesQuery.data?.workspaces ?? [];
  const activeWorkspace =
    detailQuery.data ?? workspaces.find((w) => w.id === workspaceId) ?? null;

  const navItems = [
    { label: "Overview", href: `/workspace/${workspaceId}/overview`, icon: BarChart3 },
    { label: "AI Investigations", href: `/workspace/${workspaceId}/investigations`, icon: Search },
    {
      label: "Customer Intelligence",
      href: `/workspace/${workspaceId}/customers`,
      icon: MessageSquareText,
    },
    { label: "Product Analytics", href: `/workspace/${workspaceId}/analytics`, icon: TrendingUp },
    { label: "Opportunity Hub", href: `/workspace/${workspaceId}/opportunities`, icon: Lightbulb },
    { label: "Roadmap", href: `/workspace/${workspaceId}/roadmap`, icon: Layers },
    { label: "Market Intelligence", href: `/workspace/${workspaceId}/competitors`, icon: Globe },
    { label: "Agent Control Center", href: `/workspace/${workspaceId}/agents`, icon: Activity },
    { label: "AI Evaluations", href: `/workspace/${workspaceId}/evaluations`, icon: ClipboardCheck },
    { label: "Data Sources", href: `/workspace/${workspaceId}/sources`, icon: Database },
    { label: "Settings", href: `/workspace/${workspaceId}/settings`, icon: Settings },
  ];

  const isSynthetic = activeWorkspace?.workspace_type === "synthetic";

  return (
    <WorkspaceContext.Provider
      value={{
        workspaceId,
        workspace: activeWorkspace,
        workspaces,
        isLoading: detailQuery.isLoading || workspacesQuery.isLoading,
        switchWorkspace,
        openCreateModal: () => setCreateModalOpen(true),
      }}
    >
      <div className="flex min-h-screen bg-slate-50 text-slate-900">
        {/* Persistent V1 Left Sidebar */}
        <aside className="hidden w-68 shrink-0 flex-col border-r border-slate-200 bg-white lg:flex">
          <div className="flex items-center gap-2.5 border-b border-slate-200 px-5 py-4">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600 text-white">
              <Sparkles className="h-4 w-4" />
            </div>
            <div>
              <p className="text-sm font-semibold tracking-tight text-slate-900">
                ProductPulse AI
              </p>
              <p className="text-xs text-slate-500">V1 Product Intelligence</p>
            </div>
          </div>

          {/* Workspace Switcher */}
          <div className="relative border-b border-slate-200 p-3">
            <button
              type="button"
              onClick={() => setSwitcherOpen((prev) => !prev)}
              className="flex w-full items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-left transition hover:bg-slate-100"
            >
              <div className="min-w-0">
                <p className="truncate text-xs font-semibold text-slate-900">
                  {activeWorkspace?.name ?? "Loading workspace..."}
                </p>
                <div className="mt-0.5 flex items-center gap-1.5">
                  <span
                    className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      isSynthetic
                        ? "bg-amber-100 text-amber-800"
                        : "bg-emerald-100 text-emerald-800"
                    }`}
                  >
                    {isSynthetic ? "Synthetic" : "Real-World"}
                  </span>
                  {activeWorkspace && (
                    <span className="font-mono text-[10px] text-slate-500">
                      {activeWorkspace.role}
                    </span>
                  )}
                </div>
              </div>
              <ChevronDown className="h-4 w-4 shrink-0 text-slate-500" />
            </button>

            {switcherOpen && (
              <div className="absolute right-3 left-3 z-20 mt-1.5 rounded-xl border border-slate-200 bg-white p-1.5 shadow-lg">
                <p className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  Your Workspaces
                </p>
                <div className="max-h-56 space-y-0.5 overflow-y-auto">
                  {workspaces.map((ws) => (
                    <button
                      key={ws.id}
                      type="button"
                      onClick={() => switchWorkspace(ws.id)}
                      className={`flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs transition ${
                        ws.id === workspaceId
                          ? "bg-indigo-50 font-semibold text-indigo-700"
                          : "text-slate-700 hover:bg-slate-100"
                      }`}
                    >
                      <span className="truncate pr-2">{ws.name}</span>
                      <span className="flex shrink-0 items-center gap-1.5">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                            ws.workspace_type === "synthetic"
                              ? "bg-amber-100 text-amber-800"
                              : "bg-emerald-100 text-emerald-800"
                          }`}
                        >
                          {ws.workspace_type === "synthetic" ? "Synthetic" : "Real-World"}
                        </span>
                        {ws.id === workspaceId && <Check className="h-3.5 w-3.5 text-indigo-600" />}
                      </span>
                    </button>
                  ))}
                </div>
                <div className="mt-1 border-t border-slate-100 pt-1">
                  <button
                    type="button"
                    onClick={() => {
                      setSwitcherOpen(false);
                      setCreateModalOpen(true);
                    }}
                    className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-xs font-semibold text-indigo-600 hover:bg-indigo-50"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    New Workspace
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* 6 V1 Navigation Links */}
          <nav className="flex-1 space-y-1 p-3" aria-label="Workspace navigation">
            {navItems.map(({ label, href, icon: Icon }) => {
              const isActive = pathname === href || pathname.startsWith(`${href}/`);
              return (
                <Link
                  key={href}
                  href={href}
                  className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition ${
                    isActive
                      ? "bg-indigo-50 text-indigo-700"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  {label}
                </Link>
              );
            })}

            <div className="pt-4">
              <p className="px-3 pb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Upcoming V3
              </p>
              {[{ label: "Product Artifacts", icon: FileText, tag: "V3" }].map(
                ({ label, icon: Icon, tag }) => (
                <div
                  key={label}
                  aria-disabled="true"
                  className="flex items-center justify-between rounded-lg px-3 py-2 text-sm text-slate-400"
                >
                  <span className="flex items-center gap-2.5">
                    <Icon className="h-4 w-4" />
                    {label}
                  </span>
                  <span className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] font-medium text-slate-500">
                    {tag}
                  </span>
                </div>
              ))}
            </div>
          </nav>

          <div className="border-t border-slate-200 p-4 text-xs text-slate-500">
            <p className="font-medium text-slate-700">Tenant Isolation Active</p>
            <p className="mt-0.5 font-mono text-[11px]">RLS + RBAC · ws {workspaceId.slice(0, 8)}</p>
          </div>
        </aside>

        {/* Main Column */}
        <div className="flex min-w-0 flex-1 flex-col">
          <header className="border-b border-slate-200 bg-white px-6 py-4">
            <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2.5">
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold ${
                    isSynthetic
                      ? "border-amber-200 bg-amber-50 text-amber-800"
                      : "border-emerald-200 bg-emerald-50 text-emerald-800"
                  }`}
                >
                  <Database className="h-3.5 w-3.5" />
                  {activeWorkspace?.name ?? "Workspace"} ·{" "}
                  {isSynthetic ? "Synthetic" : "Real-World"}
                </span>
                {activeWorkspace && (
                  <span className="rounded-md bg-slate-100 px-2 py-1 font-mono text-xs text-slate-600">
                    role: {activeWorkspace.role}
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2.5">
                <span className="hidden text-xs font-medium text-slate-600 sm:inline">
                  {session.user.email ?? session.user.id.slice(0, 8)}
                </span>
                {isSynthetic && (
                  <button
                    type="button"
                    onClick={() => seedMutation.mutate()}
                    disabled={seedMutation.isPending}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                  >
                    {seedMutation.isPending ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3.5 w-3.5" />
                    )}
                    Seed / Verify Demo Data
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setCreateModalOpen(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-100"
                >
                  <Plus className="h-3.5 w-3.5" />
                  New Workspace
                </button>
                <button
                  type="button"
                  onClick={() => void signOut()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-100"
                >
                  <LogOut className="h-3.5 w-3.5" />
                  Sign Out
                </button>
              </div>
            </div>

            {seedMutation.isSuccess && (
              <div className="mx-auto mt-3 flex max-w-6xl items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2 text-xs text-emerald-800">
                <CheckCircle2 className="h-4 w-4 shrink-0" />
                <span>
                  {seedMutation.data.already_seeded
                    ? "Demo workspace verified (already seeded)."
                    : "Demo workspace seeded with TaskFlow S01 + 1536d embeddings."}
                </span>
              </div>
            )}

            {detailQuery.isError && (
              <div className="mx-auto mt-3 flex max-w-6xl items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-rose-800">
                <AlertTriangle className="h-4 w-4 shrink-0" />
                <span>Workspace access error: {detailQuery.error.message}</span>
              </div>
            )}
          </header>

          <main className="mx-auto w-full max-w-6xl flex-1 px-6 py-6">{children}</main>
        </div>
      </div>

      {/* Create Workspace Modal */}
      {createModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 px-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="create-workspace-title"
        >
          <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-xl">
            <div className="flex items-center justify-between">
              <h2 id="create-workspace-title" className="text-base font-semibold text-slate-900">
                Create New Workspace
              </h2>
              <button
                type="button"
                onClick={() => setCreateModalOpen(false)}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                aria-label="Close modal"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleCreateSubmit} className="mt-4 space-y-4">
              <div>
                <label
                  htmlFor="new-workspace-name"
                  className="block text-xs font-semibold text-slate-700"
                >
                  Workspace Name
                </label>
                <input
                  id="new-workspace-name"
                  type="text"
                  required
                  minLength={2}
                  maxLength={80}
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="e.g., PostHog OSS or Acme Product"
                  className="mt-1.5 w-full rounded-lg border border-slate-300 px-3.5 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-200 focus:outline-none"
                />
              </div>

              <div>
                <label
                  htmlFor="new-workspace-type"
                  className="block text-xs font-semibold text-slate-700"
                >
                  Data Provenance Type
                </label>
                <select
                  id="new-workspace-type"
                  value={newType}
                  onChange={(e) => setNewType(e.target.value as WorkspaceType)}
                  className="mt-1.5 w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none"
                >
                  <option value="real_world">Real-World (Live / Public SaaS Data)</option>
                  <option value="synthetic">Synthetic (Sandbox / Simulated Data)</option>
                </select>
              </div>

              {createMutation.isError && (
                <p className="text-xs text-rose-700">{createMutation.error.message}</p>
              )}

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setCreateModalOpen(false)}
                  className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-100"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={createMutation.isPending || newName.trim().length < 2}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-60"
                >
                  {createMutation.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  Create Workspace
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </WorkspaceContext.Provider>
  );
}
