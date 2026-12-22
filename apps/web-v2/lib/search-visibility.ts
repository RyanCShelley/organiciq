import type { ActionContext, SerpOrganicResult } from "@/lib/engine";

export type SvTerm = {
  term: string;
  key: string;
  volume: number | null;
  bucket_id: string;
  bucket: string;
  google: { impressions: number; clicks: number; position: number | null; position_before: number | null };
  bing: { impressions: number; clicks: number; position: number | null; position_before: number | null; move: number | null };
  ser: { position: number | null; position_start: number | null; tracked: boolean; url: string | null };
  best: number | null;
  band: "top3" | "top10" | "top20" | "beyond" | "none";
  move: number | null;
  disagree: string | null;
  trend: (number | null)[];
};

export type SvTotals = { showing: number; page_one: number; clicks: number; impressions: number; position: number | null };
export type SvUpdate = { id: string; title: string; begin: string; end: string | null; summary: string | null; url: string | null };
export type SvWeek = { week: string; impressions: number | null; clicks: number | null; position: number | null };
export type SvUnsungHero = {
  query: string;
  key: string;
  page: string | null;
  impressions: number;
  impressions_before: number;
  impressions_change_pct: number | null;
  clicks: number;
  position: number | null;
  position_before: number | null;
  move: number | null;
  ctr: number | null;
  signals: string[];
  relevance_note: string;
};
export type SvAnnotation = {
  id: string;
  date: string;
  type: string;
  type_label: string;
  description: string;
  notes: string | null;
};

/** One line of the all-search table. Google's total line carries the listed-search sums beside the property totals. */
export type SvAllTotals = {
  terms: number;
  page_one: number;
  clicks: number;
  impressions: number;
  position: number | null;
  listed_clicks?: number;
  listed_impressions?: number;
};
export type SvAllPair = { now: SvAllTotals; before: SvAllTotals };
export type SvAllSearch = {
  /** `basis`: what the clicks and impressions count. Google and Bing are never added together. */
  google: SvAllPair & { brand: SvAllPair; non_brand: SvAllPair; site_totals: boolean; basis?: "site_totals" | "listed_searches" };
  bing: SvAllPair & { from: string | null; to: string | null; basis?: "listed_searches" };
  watchlist: { terms: number; google: SvAllTotals; bing: SvAllTotals };
  brand_words: string[];
};
export type SvBehind = {
  engine: "google" | "bing";
  scope: "all" | "brand" | "non_brand" | "watched" | "unwatched";
  metric: "clicks" | "impressions" | "terms" | "page_one";
};
export type SvAllTerm = { query: string; impressions: number; clicks: number; position: number | null; watched: boolean; brand: boolean };
export type SvAllTerms = { total: number; terms: SvAllTerm[] };

export type SvEngineNumbers = { impressions: number; clicks: number; position: number | null };
export type SvSuggestion = {
  id: string;
  term: string;
  reason: string;
  written_by: "ai" | "numbers";
  topic: string | null;
  swap: { id: string; term: string } | null;
  google: SvEngineNumbers | null;
  bing: SvEngineNumbers | null;
  page: string | null;
};
export type SvSuggestions = {
  generated_at: string | null;
  stale: boolean;
  ai_available: boolean;
  window_days: number;
  skipped: number;
  suggestions: SvSuggestion[];
};

export type Sv = {
  from: string;
  to: string;
  all_search: SvAllSearch;
  buckets: { id: string; name: string }[];
  terms_total: number;
  /** The one SE Ranking engine the rank checks come from. */
  rank_engine?: { site_engine_id: string; name: string | null; other_engines: number } | null;
  now: SvTotals;
  before: SvTotals;
  bing_now: SvTotals;
  bing_before: SvTotals;
  bing_site: { now: SvTotals; before: SvTotals };
  distribution: { now: Record<string, number>; before: Record<string, number> };
  weeks: string[];
  series: SvWeek[];
  google_site_series: SvWeek[];
  bing_series: SvWeek[];
  bing_site_series: SvWeek[];
  bing_series_scope: "watchlist" | "site" | "none";
  winners: SvTerm[];
  losers: SvTerm[];
  bing_winners: SvTerm[];
  bing_losers: SvTerm[];
  terms: SvTerm[];
  unsung_heroes: SvUnsungHero[];
  annotations: SvAnnotation[];
  updates: SvUpdate[];
  sources: {
    google_through: string | null;
    ser_tracked: number;
    bing_terms: number;
    has_bing: boolean;
    bing_through: string | null;
    bing_site_terms: number;
    ser_from: string | null;
    ser_to: string | null;
  };
};

export type SvSerp = {
  pulled_on: string;
  features: string[];
  item_types: string[];
  holders: Record<string, string[]>;
  results: SerpOrganicResult[];
  questions: string[];
  reading: (ActionContext["intent"] & { search?: string; labels?: string[] }) | null;
};

export type SvDetail = {
  term: string;
  pages: { url: string; impressions: number; clicks: number; position: number | null }[];
  competitors: { domain: string; position: number; url: string | null }[];
  competitors_read_on: string | null;
  serp: SvSerp | null;
};
