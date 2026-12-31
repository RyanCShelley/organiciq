import type { Metadata } from "next";
import { notFound, redirect } from "next/navigation";

import { ApiError, apiFetch } from "@/lib/api";
import { auth } from "@/lib/auth";
import type { WorkspaceIndex } from "@/lib/workspace";

import { Workspace } from "./Workspace";

export const metadata: Metadata = { title: "Client workspace" };
export const dynamic = "force-dynamic";

export default async function WorkspacePage() {
  if (!(await auth())) redirect("/login?callbackUrl=%2Fworkspace");

  let data: WorkspaceIndex;
  try {
    data = await apiFetch<WorkspaceIndex>("/v2/workspace");
  } catch (error) {
    if (error instanceof ApiError && (error.status === 403 || error.status === 404)) notFound();
    throw error;
  }

  return <Workspace initial={data} />;
}
