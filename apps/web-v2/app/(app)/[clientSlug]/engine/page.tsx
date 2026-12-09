import { notFound } from "next/navigation";

import { EngineScreen } from "@/components/EngineScreen";
import { ApiError, apiFetch } from "@/lib/api";
import { findClient } from "@/lib/clients";
import {
  EMPTY_OVERVIEW,
  EMPTY_PLAN,
  REJECTION_REASONS,
  type EngineKind,
  type EngineOverview,
  type LeadsCandidates,
  type RejectionReasonsResponse,
  type TaskPlan,
  type TrafficCandidates,
  type VisibilityCandidates,
} from "@/lib/engine";
import { currentMonth, type ClientFocus } from "@/lib/focus";
import { lastCompleteMonth } from "@/lib/review";
import type { Watchlist } from "@/lib/watchlist";

export const metadata = { title: "Decision engine" };

export default async function EnginePage({
  params,
  searchParams,
}: {
  params: Promise<{ clientSlug: string }>;
  searchParams: Promise<{ bucket?: string; show?: string; term?: string; plan?: string }>;
}) {
  const { clientSlug } = await params;
  const { bucket: requestedBucket, show, term, plan: requestedPlan } = await searchParams;
  const client = await findClient(clientSlug);
  if (!client) notFound();

  const month = lastCompleteMonth();
  const workMonth = currentMonth();
  // ?plan=YYYY-MM shows an earlier month's plan. New work is still approved for the current month, so its plan is always loaded too.
  const pastMonth = requestedPlan && /^\d{4}-(0[1-9]|1[0-2])$/.test(requestedPlan) && requestedPlan < workMonth ? requestedPlan : null;
  const [focus, watchlist, plan, pastPlan, team, rejectionReasons] = await Promise.all([
    apiFetch<ClientFocus | null>(`/v2/focus/${workMonth}`, { clientId: client.id }),
    apiFetch<Watchlist>("/v2/watchlist", { clientId: client.id }),
    apiFetch<TaskPlan>(`/v2/engine/tasks?month=${workMonth}`, { clientId: client.id }).catch(() => EMPTY_PLAN),
    pastMonth
      ? apiFetch<TaskPlan>(`/v2/engine/tasks?month=${pastMonth}`, { clientId: client.id }).catch(() => ({ ...EMPTY_PLAN, month: pastMonth }))
      : Promise.resolve(null),
    // Who can be assigned: everyone in Teamwork. If Teamwork cannot be reached, fall back to the client's team (admins only).
    apiFetch<{ email: string; name: string | null }[]>("/v2/engine/tasks/people", { clientId: client.id }).then((rows) =>
      rows.length > 0 ? rows : Promise.reject(new Error("empty")),
    ).catch(() =>
      apiFetch<{ email: string; name: string | null; is_active: boolean }[]>(`/admin/clients/${client.id}/team`)
        .then((rows) => rows.filter((r) => r.is_active).map((r) => ({ email: r.email, name: r.name })))
        .catch(() => [] as { email: string; name: string | null }[]),
    ),
    apiFetch<RejectionReasonsResponse>("/v2/engine/rejection-reasons")
      .then((res) => (res.reasons?.length ? res.reasons : REJECTION_REASONS))
      .catch(() => REJECTION_REASONS),
  ]);

  // The bucket in the URL wins; a deep-linked ?term= defaults to site-wide when bucket is omitted; otherwise the focus bucket, otherwise whole site.
  const bucketId =
    requestedBucket === "site"
      ? null
      : (requestedBucket ?? (term ? null : (focus?.bucket_id ?? null)));
  // A tab in the URL wins; a deep-linked ?term= opens Visibility; otherwise the focus chosen for this month.
  const kind: EngineKind | null =
    show === "visibility" || show === "traffic" || show === "leads"
      ? show
      : term
        ? "visibility"
        : (focus?.focus ?? null);

  let data: VisibilityCandidates | null = null;
  let traffic: TrafficCandidates | null = null;
  let leads: LeadsCandidates | null = null;
  let overview: EngineOverview = EMPTY_OVERVIEW;
  let error: string | null = null;
  if (kind === "traffic" || kind === "leads") {
    try {
      const query = new URLSearchParams({ month });
      if (bucketId) query.set("bucket_id", bucketId);
      if (kind === "traffic") traffic = await apiFetch<TrafficCandidates>(`/v2/engine/traffic?${query}`, { clientId: client.id });
      else leads = await apiFetch<LeadsCandidates>(`/v2/engine/leads?${query}`, { clientId: client.id });
    } catch (e) {
      error = e instanceof ApiError ? e.message : "The candidate list could not be built: the API did not answer.";
    }
  }
  if (kind === "visibility") {
    try {
      const focusBucket = focus?.bucket_id ? `&focus_bucket_id=${focus.bucket_id}` : "";
      overview = await apiFetch<EngineOverview>(`/v2/engine/visibility/buckets?month=${month}${focusBucket}`, {
        clientId: client.id,
      });
      const query = new URLSearchParams({ month });
      if (bucketId) query.set("bucket_id", bucketId);
      data = await apiFetch<VisibilityCandidates>(`/v2/engine/visibility?${query}`, { clientId: client.id });
    } catch (e) {
      error = e instanceof ApiError ? e.message : "The candidate list could not be built: the API did not answer.";
    }
  }

  return (
    <EngineScreen
      client={client}
      workMonth={workMonth}
      focus={focus}
      buckets={watchlist.buckets.map((b) => ({ id: b.id, name: b.name }))}
      bucketId={bucketId}
      kind={kind}
      data={data}
      traffic={traffic}
      leads={leads}
      overview={overview}
      plan={plan}
      pastPlan={pastPlan}
      team={team}
      error={error}
      rejectionReasons={rejectionReasons}
      initialTerm={term ?? null}
    />
  );
}
