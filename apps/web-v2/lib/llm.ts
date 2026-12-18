export type Pair = { current: number; previous: number | null; delta: number | null };

export type LlmRunInfo = {
  id: string;
  started_at: string;
  completed_at: string | null;
  status: string;
  platforms: string[];
  total_calls: number | null;
  total_errors: number;
  estimated_cost_usd: number | null;
  triggered_by: string | null;
  error: string | null;
};

export type PlatformRow = {
  platform: string;
  queries_checked: number;
  by_type: { cited_mentioned: number; cited: number; mentioned: number; not_visible: number };
  mentions: Pair;
  citations: Pair;
  visibility_rate: Pair;
  avg_brand_rank: { current: number | null; previous: number | null };
};

export type SovRow = {
  topic_cluster: string;
  brand: string;
  is_self: boolean;
  mentions: Pair;
  share: Pair;
  responses: number;
  /** The share in each run of the month, oldest first (month view only). */
  by_run?: (number | null)[];
};

export type MonthSov = {
  month: string | null;
  months: string[];
  brand: string;
  runs: { id: string; started_at: string }[];
  previous_runs: number;
  answers: number;
  share_of_voice: SovRow[];
};

export type QueryRow = {
  query: string;
  keyword: string | null;
  topic_cluster: string | null;
  by_platform: Record<string, string>;
  score: number;
  max_score: number;
  previous_score: number | null;
  change: number | null;
  avg_brand_rank: number | null;
  top_competitors: { name: string; count: number }[];
};

export type ReadingCount = { answers: number; mentioned: number; cited: number };

export type LlmOverview = {
  brand: string;
  runs: LlmRunInfo[];
  /** A run in progress; `answered` is how many of its calls have come back. */
  running: (LlmRunInfo & { answered?: number }) | null;
  /** A run job is waiting its turn or under way on the worker. */
  queued?: boolean;
  /** The newest run job, when it ended badly and nothing has run since. */
  last_failure?: { at: string; status: "failed" | "partial"; message: string; run_completed: boolean } | null;
  run: LlmRunInfo | null;
  previous_run?: LlmRunInfo | null;
  summary?: { mentions: Pair; citations: Pair; visibility_rate: Pair; responses: number };
  platforms?: PlatformRow[];
  share_of_voice?: SovRow[];
  queries?: QueryRow[];
  movers?: { improved: QueryRow[]; declined: QueryRow[] };
  /** `all_search`: every platform in the run was asked with web search on. */
  trend?: { run_id: string; started_at: string; visibility_rate: number; mentions: number; citations: number; all_search?: boolean }[];
  /** Each platform's answers with search on and from memory, side by side. A side is null where the run has none. */
  readings?: { platform: string; memory: ReadingCount | null; search: ReadingCount | null }[];
  errors?: { platform: string; message: string; count: number }[];
  other_brands?: { name: string; count: number }[];
  brand_check?: {
    platforms: { platform: string; answers: number; site_cited: number }[];
    prompts: {
      query: string;
      topic_cluster: string | null;
      by_platform: Record<string, string>;
      by_platform_detail?: Record<string, string>;
    }[];
  };
};

export type LlmSettings = {
  brand_name: string;
  brand_patterns: string[];
  domain: string;
  check_cadence?: "daily" | "weekly" | "monthly";
  competitors: { domain: string; name: string; patterns: string[] }[];
  prompts: number;
  clusters: string[];
  extra_prompts: { id: string; prompt: string; topic_cluster: string }[];
  /** Runs also ask each platform with web search off. */
  ask_memory?: boolean;
  platforms: { key: string; name: string; enabled: boolean; model?: string; readings?: ("memory" | "search")[] }[];
  calls_per_run: number;
};

export type LlmResponseRow = {
  query: string;
  keyword: string | null;
  topic_cluster: string | null;
  platform: string;
  /** search: web search was on. memory: it was off. */
  reading?: "search" | "memory";
  model?: string | null;
  visibility: string | null;
  asked_by_name: boolean;
  brand_mentioned: boolean;
  url_cited: boolean;
  cited_urls: string[];
  position: string | null;
  brand_rank: number | null;
  competitors: string[];
  other_brands: string[];
  answer: string | null;
  error: string | null;
  run_started_at?: string;
  run_id?: string;
};

export type LlmResult<T> = { ok: true; value: T } | { ok: false; error: string };
