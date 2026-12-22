export type ShDuplicateGroup = { text: string; urls: string[]; count: number };
export type ShSeverity = "high" | "medium" | "low";
export type ShIssueSource = "seo" | "geo";

export type ShPageIssue = {
  source: ShIssueSource;
  key: string;
  label: string;
  severity: ShSeverity;
  subject?: string | null;
  problem: string;
  fix: string;
};

export type ShPageEntry = {
  planning_context?: { priority_page: boolean; conversion: boolean; reason: string; next_step: string | null };
  url: string;
  issue_count: number;
  seo_count: number;
  geo_count: number;
  highest_severity: ShSeverity;
  issues: ShPageIssue[];
};

export type ShCheck = {
  key: string;
  label: string;
  weight: number;
  score: number | null;
  measured?: boolean;
  unknown?: number;
  affected: number;
  total: number;
  detail: string;
  urls: string[];
  duplicate_groups?: ShDuplicateGroup[];
};
export type ShItem = { text: string; url: string | null; subject?: string | null; problem?: string | null; fix?: string | null };
export type ShSignal = { key: string; label: string; weight: number; score: number | null; measured: boolean; detail: Record<string, unknown>; note: string; summary: string | null; items: ShItem[]; affected: number };
export type ShChange = { key: string; label: string; new: string[]; fixed: string[]; new_count: number; fixed_count: number };

export type ShData = {
  planning_focus?: "visibility" | "traffic" | "leads" | null;
  planning_month?: string;
  maintenance_rules?: string[];
  month: string;
  locked: boolean;
  crawl_date: string;
  crawl: { date: string; pages: number; limit: number; hit_limit: boolean };
  ai_performance?: { responses: number; runs: number; visibility_rate: number; mentions: number; citations: number; share_pct: number | null } | null;
  seo: { checked_pages?: number; measured_weight?: number; partial?: boolean; score: number; grade: string; checks: ShCheck[]; pages: number };
  geo: { version?: number; measured_weight?: number; score: number | null; grade: string | null; signals: ShSignal[]; partial: boolean; answers?: { run_date: string; answers: number; platforms_naming: string[] } | null };
  previous: { month: string; seo: number; geo: number | null; crawl_date: string } | null;
  changes: ShChange[];
  by_page?: ShPageEntry[];
  site_wide?: ShPageIssue[];
};

export type ShCrawlSummary = { month: string; crawl_date: string; seo?: number | null; geo?: number | null };

export type ShResponse = {
  month: string | null;
  months: string[];
  crawls?: ShCrawlSummary[];
  compare_to?: string | null;
  data: ShData | null;
};

/** One reading from "Check this page now". `unknown` was not read (the detail says why); it is never shown as a failure. */
export type PcCheck = {
  group: "seo" | "geo";
  key: string;
  label: string;
  state: "clean" | "problem" | "info" | "unknown";
  detail: string;
  fix: string | null;
};

/** One page read on demand, kept apart from the site crawl. */
export type PageCheck = {
  url: string;
  normalized_url: string;
  checked_at: string;
  checked_by: string;
  read: { ok: boolean; reason: string | null };
  crawl: { date: string | null; has_page: boolean };
  checks: PcCheck[];
  facts: { title?: string; description?: string; h1?: string; word_count?: number; headings?: number; links_out?: number; status_code?: number | null };
  waiting: { key: string; label: string; has_data: boolean; detail: string }[];
  changes: { field: string; was: string | number | null; now: string | number | null }[];
  counts: { seo: number; geo: number };
  /** Absent on a check stored before page scores existed. */
  scores?: { seo: PcScore | null; geo: PcScore | null; why_not: string | null };
};

/** One signal of a page score: the site audit's weight, and null where this read could not measure it. */
export type PcSignal = { key: string; label: string; weight: number; score: number | null; points: number | null; note: string };
export type PcScore = { score: number | null; grade: string | null; measured_weight: number; total_weight: number; not_measured: string[]; signals: PcSignal[] };

export type PageCheckSummary = { url: string; normalized_url: string; checked_at: string; checked_by: string; was_read: boolean; seo_count: number; geo_count: number; seo_score?: number | null; geo_score?: number | null };
