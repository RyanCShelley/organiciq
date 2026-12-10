import { notFound } from "next/navigation";

import { QuickAudits } from "@/components/QuickAudits";
import { ApiError, apiFetch } from "@/lib/api";
import { findClient } from "@/lib/clients";
import type { PageCheck, PageCheckSummary } from "@/lib/site-health";

export const metadata = { title: "Quick audits" };

export default async function QuickAuditsPage({
  params,
  searchParams,
}: {
  params: Promise<{ clientSlug: string }>;
  searchParams: Promise<{ page?: string; check?: string }>;
}) {
  const { clientSlug } = await params;
  const { page, check } = await searchParams;
  const client = await findClient(clientSlug);
  if (!client) notFound();

  let checks: PageCheckSummary[] = [];
  let open: PageCheck | null = null;
  let error: string | null = null;
  try {
    checks = (await apiFetch<{ checks: PageCheckSummary[] }>("/v2/site-health/page-checks", { clientId: client.id })).checks;
    // Open the page named in the address, or the one checked last.
    const wanted = page?.trim() || checks[0]?.normalized_url;
    if (wanted && check !== "1") {
      open = (await apiFetch<{ check: PageCheck | null }>(`/v2/site-health/page-check?url=${encodeURIComponent(wanted)}`, { clientId: client.id })).check;
    }
  } catch (e) {
    error = e instanceof ApiError ? e.message : "Quick audits could not be read: the API did not answer.";
  }

  return <QuickAudits client={client} checks={checks} open={open} error={error} address={page?.trim() ?? ""} runNow={check === "1" && Boolean(page?.trim())} />;
}
