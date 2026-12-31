"use client";

// Synthetic data for a temporary local preview of the real component.
// This fixture has no app route and never makes network requests.
import { useRef } from "react";

import { Workspace, type WorkspaceTransport } from "../../app/workspace/Workspace";
import type { WorkspaceClient, WorkspaceFolder, WorkspaceIndex } from "../../lib/workspace";

const pool: WorkspaceClient[] = [
  { id: "00000000-0000-4000-8000-000000000001", name: "Northline Dental", slug: "northline", domain: "northline.example" },
  { id: "00000000-0000-4000-8000-000000000002", name: "Juniper Electrical", slug: "juniper", domain: "juniper.example" },
  { id: "00000000-0000-4000-8000-000000000003", name: "Marsh Studio", slug: "marsh", domain: "marsh.example" },
];

function folder(client: WorkspaceClient): WorkspaceFolder {
  const ready = client.id === pool[0].id;
  const detail = {
    client,
    checks: {
      google: `sc-domain:${client.domain}`,
      ga4: ready ? "902001" : null,
      events: ready ? ["form_submit", "call_click"] : [],
      crawl: ready ? "2026-12-18" : null,
      profile: {
        goal: ready ? "45 qualified leads per month" : null,
        customer: ready ? "Families looking for nearby dental care" : "Homeowners planning electrical repairs",
        voice: ready ? "Clear, warm and reassuring" : "Direct and practical",
        competitors: ready ? ["willow.example", "wren.example"] : [],
      },
    },
    confirmed: ready ? ["google", "ga4", "events", "crawl", "profile"] : [],
    revision: "0",
    used_usd: ready ? 0.27 : 0,
    history: ready ? [{
      question: "How many visits became leads?",
      answer: "36 visits became leads between Nov 29 and Dec 26, compared with 31 in the previous period. The lead rate was 4.5%, including 9 paid leads.",
    }] : [],
    report: {
      start: "2026-11-29",
      end: "2026-12-26",
      previous_start: "2026-11-01",
      previous_end: "2026-11-28",
      metrics: {
        clicks: { value: ready ? 411 : null, previous: ready ? 384 : null, source: "Search Console", reason: ready ? null : "Confirm the selected listing" },
        impressions: { value: ready ? 24120 : null, previous: ready ? 21640 : null, source: "Search Console", reason: ready ? null : "Confirm the selected listing" },
        visits: { value: ready ? 800 : null, previous: ready ? 775 : null, source: "GA4", reason: ready ? null : "Confirm the property" },
        leads: { value: ready ? 36 : null, previous: ready ? 31 : null, source: "GA4", reason: ready ? null : "Check the lead events" },
        lead_rate: { value: ready ? 4.5 : null, previous: ready ? 4 : null, source: "GA4", reason: ready ? null : "Check the lead events" },
        paid_leads: { value: ready ? 9 : null, previous: ready ? 7 : null, source: "GA4", reason: ready ? null : "Check the lead events" },
      },
    },
  } satisfies Omit<WorkspaceFolder, "comparison">;
  const comparison = structuredClone(detail.report);
  if (!ready) {
    comparison.metrics.clicks = { value: 187, previous: 210, source: "Search Console", reason: null };
    comparison.metrics.impressions = { value: 13900, previous: 13700, source: "Search Console", reason: null };
  }
  return { ...detail, comparison };
}

export function WorkspaceFixture({ empty = false }: { empty?: boolean }) {
  const initial: WorkspaceIndex = { single_client: empty, clients: empty ? [] : pool.slice(0, 2), total_usd: empty ? 0 : 0.27, cap_usd: 20 };
  const enabled = useRef(new Map(initial.clients.map((client) => [client.id, folder(client)])));
  const hidden = useRef(new Map<string, WorkspaceFolder>());
  const request: WorkspaceTransport = async <T,>(params?: Record<string, string>, options?: { body?: unknown; signal?: AbortSignal }) => {
    const id = params?.client;
    const body = options?.body as { question?: string; confirmed?: WorkspaceFolder["confirmed"]; events?: string[] } | null;
    const current = id ? enabled.current.get(id) : null;
    let result: unknown;
    if (params?.action === "eligible") {
      result = pool.filter((client) => !enabled.current.has(client.id));
    } else if (params?.action === "activate" && id) {
      const entry = pool.find((client) => client.id === id);
      if (!entry) throw new Error("Unknown fixture client.");
      enabled.current.set(id, hidden.current.get(id) ?? folder(entry));
      hidden.current.delete(id);
      result = entry;
    } else if (current) {
      if (params?.action === "deactivate") {
        hidden.current.set(current.client.id, current);
        enabled.current.delete(current.client.id);
        result = { ok: true };
      } else if (params?.action === "chat") {
        const answer = current.report.metrics.leads.value === null
          ? "Leads and lead rate are not verified for these dates."
          : `Leads · ${current.report.metrics.leads.value}\nLead rate · ${current.report.metrics.lead_rate.value}%`;
        current.history = [...current.history, { question: body?.question ?? "", answer }];
        result = { answer };
      } else if (params?.action === "check") {
        current.confirmed = body?.confirmed ?? [];
        for (const metric of ["clicks", "impressions"] as const) {
          const source = current.comparison.metrics[metric];
          current.report.metrics[metric] = current.confirmed.includes("google")
            ? { ...source }
            : { ...source, value: null, previous: null, reason: "Confirm the selected listing" };
        }
        current.revision = String(Number(current.revision) + 1);
        result = {};
      } else if (params?.action === "preview") {
        result = { token: "fixture", start: "2024-12-04", end: "2027-01-02", events: body?.events, needs_approval: true, reason: null };
      } else if (params?.action === "confirm") {
        current.checks.events = body?.events ?? [];
        current.confirmed = current.confirmed.filter((key) => key !== "events");
        current.revision = String(Number(current.revision) + 1);
        result = {};
      } else {
        result = current;
      }
    } else {
      result = { ...initial, clients: [...enabled.current.values()].map((entry) => entry.client) };
    }
    return structuredClone(result) as T;
  };
  return <Workspace initial={initial} transport={request} />;
}
