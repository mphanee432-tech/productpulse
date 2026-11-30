import type { ReactNode } from "react";
import { WorkspaceLayoutLoader } from "@/components/workspace-layout-loader";

interface WorkspaceLayoutProps {
  children: ReactNode;
  params: Promise<{ id: string }>;
}

export default async function WorkspaceLayout({ children, params }: WorkspaceLayoutProps) {
  const { id } = await params;
  return <WorkspaceLayoutLoader workspaceId={id}>{children}</WorkspaceLayoutLoader>;
}
