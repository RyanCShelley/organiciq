"use server";

import { revalidatePath } from "next/cache";
import { unstable_rethrow } from "next/navigation";

import { ApiError, apiFetch } from "@/lib/api";
import type { SvAllTerms, SvBehind, SvDetail, SvSuggestions } from "@/lib/search-visibility";

function revalidateWatchlistSearchRoutes(slug?: string) {
  if (!slug) return;
  revalidatePath(`/${slug}/search-visibility`);
  revalidatePath(`/${slug}/watchlist`);
  revalidatePath(`/${slug}/settings/watchlist`);
  revalidatePath(`/${slug}/focus`);
}

export async function termDetailAction(clientId: string, term: string, from: string, to: string): Promise<{ ok: true; detail: SvDetail } | { ok: false; error: string }> {
  try {
    const q = new URLSearchParams({ term, from, to });
    return { ok: true, detail: await apiFetch<SvDetail>(`/v2/search-visibility/term?${q}`, { clientId }) };
  } catch (error) {
    return { ok: false, error: error instanceof ApiError ? error.message : "The term could not be read: the API did not answer." };
  }
}

export async function addWatchlistKeywordAction(
  clientId: string,
  payload: { keyword: string; bucket_id?: string | null; bucket_name?: string | null; notes?: string | null },
  slug?: string,
): Promise<
  | {
      ok: true;
      result: {
        id: string;
        keyword: string;
        keyword_key: string;
        bucket_id: string;
        bucket_name: string;
        created: boolean;
        bucket_created: boolean;
      };
    }
  | { ok: false; error: string }
> {
  try {
    const result = await apiFetch<{
      id: string;
      keyword: string;
      keyword_key: string;
      bucket_id: string;
      bucket_name: string;
      created: boolean;
      bucket_created: boolean;
    }>("/v2/watchlist/keywords", { method: "POST", clientId, body: payload });
    revalidateWatchlistSearchRoutes(slug);
    return { ok: true, result };
  } catch (error) {
    unstable_rethrow(error);
    return {
      ok: false,
      error: error instanceof ApiError ? error.message : "The keyword could not be added: the API did not answer.",
    };
  }
}

export async function removeWatchlistKeywordAction(
  clientId: string,
  keywordId: string,
  slug?: string,
): Promise<{ ok: true } | { ok: false; error: string }> {
  try {
    await apiFetch<void>(`/v2/watchlist/keywords/${encodeURIComponent(keywordId)}`, {
      method: "DELETE",
      clientId,
    });
    revalidateWatchlistSearchRoutes(slug);
    return { ok: true };
  } catch (error) {
    unstable_rethrow(error);
    return {
      ok: false,
      error: error instanceof ApiError ? error.message : "The keyword could not be removed: the API did not answer.",
    };
  }
}

export async function logVisibilityCheckAction(
  clientId: string,
  date: string,
  description: string,
  page?: string,
  notes?: string,
): Promise<{ ok: true; id: string } | { ok: false; error: string }> {
  try {
    const res = await apiFetch<{ id: string }>("/v2/annotations", {
      method: "POST",
      clientId,
      body: {
        date,
        description,
        notes: notes?.trim() || null,
        page: page?.trim() || null,
        type: "visibility_check",
      },
    });
    return { ok: true, id: res.id };
  } catch (error) {
    return {
      ok: false,
      error: error instanceof ApiError ? error.message : "The visibility check could not be saved: the API did not answer.",
    };
  }
}

export type VisibilityCheckEntry = { id: string; date: string; description: string; notes: string | null };

/** The same log, changed: used once a check is saved, so adding to it does not write a second entry. */
export async function updateVisibilityCheckAction(
  clientId: string,
  id: string,
  date: string,
  description: string,
  notes: string,
): Promise<{ ok: true; id: string } | { ok: false; error: string }> {
  try {
    await apiFetch(`/v2/annotations/${id}`, { method: "PATCH", clientId, body: { date, description, notes } });
    return { ok: true, id };
  } catch (error) {
    return {
      ok: false,
      error: error instanceof ApiError ? error.message : "The visibility check could not be saved: the API did not answer.",
    };
  }
}

/** The logged visibility checks, newest first. */
export async function visibilityChecksAction(clientId: string): Promise<VisibilityCheckEntry[]> {
  try {
    const res = await apiFetch<{ entries: (VisibilityCheckEntry & { type: string })[] }>("/v2/annotations", { clientId });
    return (res.entries ?? []).filter((e) => e.type === "visibility_check").map(({ id, date, description, notes }) => ({ id, date, description, notes }));
  } catch {
    return [];
  }
}

export async function allTermsAction(
  clientId: string,
  from: string,
  to: string,
  behind: SvBehind,
): Promise<{ ok: true; result: SvAllTerms } | { ok: false; error: string }> {
  try {
    const q = new URLSearchParams({ from, to, engine: behind.engine, scope: behind.scope, metric: behind.metric });
    return { ok: true, result: await apiFetch<SvAllTerms>(`/v2/search-visibility/all-terms?${q}`, { clientId }) };
  } catch (error) {
    return { ok: false, error: error instanceof ApiError ? error.message : "The terms could not be read: the API did not answer." };
  }
}

type SuggestionsResult = { ok: true; result: SvSuggestions } | { ok: false; error: string };

export async function suggestionsAction(clientId: string): Promise<SuggestionsResult> {
  try {
    return { ok: true, result: await apiFetch<SvSuggestions>("/v2/search-visibility/suggestions", { clientId }) };
  } catch (error) {
    return { ok: false, error: error instanceof ApiError ? error.message : "The suggestions could not be read: the API did not answer." };
  }
}

export async function refreshSuggestionsAction(clientId: string): Promise<SuggestionsResult> {
  try {
    return { ok: true, result: await apiFetch<SvSuggestions>("/v2/search-visibility/suggestions/refresh", { method: "POST", clientId }) };
  } catch (error) {
    return { ok: false, error: error instanceof ApiError ? error.message : "The suggestions could not be rebuilt: the API did not answer." };
  }
}

export async function decideSuggestionAction(
  clientId: string,
  suggestionId: string,
  action: "add" | "swap" | "skip",
  slug?: string,
): Promise<SuggestionsResult> {
  try {
    const result = await apiFetch<SvSuggestions>(`/v2/search-visibility/suggestions/${encodeURIComponent(suggestionId)}`, {
      method: "POST",
      clientId,
      body: { action },
    });
    if (action !== "skip") revalidateWatchlistSearchRoutes(slug);
    return { ok: true, result };
  } catch (error) {
    unstable_rethrow(error);
    return { ok: false, error: error instanceof ApiError ? error.message : "That could not be saved: the API did not answer." };
  }
}
