export type WorkspaceClient = { id: string; name: string; slug: string; domain: string };
export type WorkspaceIndex = { single_client: boolean; clients: WorkspaceClient[]; total_usd: number; cap_usd: number };
export type CheckKey = "google" | "ga4" | "events" | "crawl" | "profile";
export type MetricKey = "clicks" | "impressions" | "visits" | "leads" | "lead_rate" | "paid_leads";

export type WorkspaceReport = {
  start: string;
  end: string;
  previous_start: string;
  previous_end: string;
  metrics: Record<MetricKey, { value: number | null; previous: number | null; source: string; reason: string | null; previous_reason?: string | null }>;
};

export type WorkspaceFolder = {
  client: WorkspaceClient;
  checks: {
    google: string | null;
    ga4: string | null;
    events: string[];
    crawl: string | null;
    profile: { goal: string | null; customer: string | null; voice: string | null; competitors: string[] };
  };
  confirmed: CheckKey[];
  revision: string;
  used_usd: number;
  history: { question: string; answer: string }[];
  report: WorkspaceReport;
  comparison: WorkspaceReport;
};

export type RepullPreview = {
  start: string | null;
  end: string | null;
  token: string;
  events: string[];
  needs_approval: boolean;
  reason: string | null;
};

export function selectWorkspaceClient(clients: WorkspaceClient[], id: string | null): WorkspaceClient | null {
  return clients.find((client) => client.id === id) ?? null;
}

export function formatWorkspaceDate(date: string): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return date;
  return new Intl.DateTimeFormat("en", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }).format(new Date(date + "T00:00:00Z"));
}
