"use server";

import { revalidatePath } from "next/cache";

import { ApiError, apiFetch } from "@/lib/api";
import type { PageCheck } from "@/lib/site-health";

export type CrawlTriggerResult =
  | { ok: true; queued: string[] }
  | { ok: false; error: string };

export async function triggerSiteCrawlAction(clientId: string, slug: string): Promise<CrawlTriggerResult> {
  try {
    const res = await apiFetch<{ queued: string[] }>("/v2/connections/pull", {
      method: "POST",
      clientId,
      body: { sources: ["site_crawl"] },
    });
    revalidatePath(`/${slug}/site-health`);
    return { ok: true, queued: res.queued ?? [] };
  } catch (error) {
    return {
      ok: false,
      error: error instanceof ApiError ? error.message : "Could not start site crawl: the API did not answer.",
    };
  }
}

type R<T> = { ok: true; value: T } | { ok: false; error: string };

/** Read one page of the client's site now, without crawling the rest. The result is kept apart from the crawl. */
export async function checkPageAction(clientId: string, url: string): Promise<R<PageCheck>> {
  try {
    return { ok: true, value: await apiFetch<PageCheck>("/v2/site-health/page-check", { method: "POST", clientId, body: { url } }) };
  } catch (error) {
    return { ok: false, error: error instanceof ApiError ? error.message : "The page could not be checked: the API did not answer." };
  }
}

/** The check kept for a page, if it has been checked. */
export async function storedPageCheckAction(clientId: string, url: string): Promise<R<PageCheck | null>> {
  try {
    const res = await apiFetch<{ check: PageCheck | null }>(`/v2/site-health/page-check?url=${encodeURIComponent(url)}`, { clientId });
    return { ok: true, value: res.check };
  } catch (error) {
    return { ok: false, error: error instanceof ApiError ? error.message : "The check could not be read: the API did not answer." };
  }
}
