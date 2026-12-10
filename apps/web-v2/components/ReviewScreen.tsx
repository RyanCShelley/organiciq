"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { Fragment, useEffect, useState, useTransition } from "react";

import { clearFocusAction, saveFocusAction } from "@/app/(app)/[clientSlug]/focus/actions";
import { reachAction, rerunReviewAction } from "@/app/(app)/[clientSlug]/review/actions";
import { Band, LeadsCards, SectionHead, TrafficCards, VisibilityCards } from "@/components/review/Sections";
import { Spinner } from "@/components/ui/Spinner";
import type { Client } from "@/lib/api";
import type { BucketOverview, ShippedResult } from "@/lib/engine";
import { FOCUSES, monthLabel, type ClientFocus, type FocusValue } from "@/lib/focus";
import type { Pair, Review, Visibility, VisibilityAi, VisibilityTerm } from "@/lib/review";

const num = (n: number | null | undefined, digits = 0) =>
  n == null ? "–" : n.toLocaleString(undefined, { maximumFractionDigits: digits });

const STATUS_STYLE: Record<string, string> = {
  "Top 3": "bg-green-50 text-green-800",
  "Page 1": "bg-green-50 text-green-800",
  "Page 2": "bg-amber-50 text-amber-800",
  "Beyond page 2": "bg-[var(--bg)] text-[var(--text-secondary)]",
  "Barely showing": "bg-[var(--bg)] text-[var(--text-secondary)]",
  "Not showing": "bg-red-50 text-red-800",
};

/** A position moved by this many places; lower is better, so a smaller number is an improvement. */
function PositionCell({ pair }: { pair: Pair }) {
  if (pair.current == null) return <span className="text-[var(--text-tertiary)]">–</span>;
  const gain = pair.previous != null ? pair.previous - pair.current : null;
  return (
    <span className="tabular-nums">
      {pair.current.toFixed(1)}
      {gain != null && Math.abs(gain) >= 0.5 ? (
        <span className={`ml-1 text-xs ${gain > 0 ? "text-green-700" : "text-red-700"}`}>
          {gain > 0 ? "▲" : "▼"}
          {Math.abs(gain).toFixed(1)}
        </span>
      ) : null}
    </span>
  );
}

function ImpressionsCell({ pair }: { pair: Pair }) {
  const change = pair.change_pct;
  return (
    <span className="tabular-nums">
      {num(pair.current)}
      {change != null && Math.abs(change) >= 1 ? (
        <span className={`ml-1 text-xs ${change > 0 ? "text-green-700" : "text-red-700"}`}>
          {change > 0 ? "▲" : "▼"}
          {Math.abs(change).toFixed(0)}%
        </span>
      ) : null}
    </span>
  );
}

function FocusPanel({
  client,
  planMonth,
  focus,
  buckets,
  reach,
  choice,
  setChoice,
}: {
  client: Client;
  planMonth: string;
  focus: ClientFocus | null;
  buckets: { id: string; name: string }[];
  reach: BucketOverview[];
  choice: FocusValue | null;
  setChoice: (value: FocusValue | null) => void;
}) {
  const [bucketId, setBucketId] = useState(focus?.bucket_id ?? "");
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  const picked = reach.find((x) => x.id === bucketId);
  const thinPick = picked && picked.reach === "thin" ? picked : null;
  const better = [...reach].filter((x) => x.id !== bucketId && x.strong > 0).sort((a, b) => b.expected_extra_clicks - a.expected_extra_clicks)[0];

  function run(task: () => Promise<{ ok: true } | { ok: false; error: string }>, then?: () => void) {
    setError(null);
    setSaved(false);
    startTransition(async () => {
      const result = await task();
      if (result.ok) {
        setSaved(true);
        then?.();
      } else setError(result.error);
    });
  }

  const hint = FOCUSES.find((o) => o.value === choice)?.hint;

  return (
    <section aria-label="Focus" className="rounded-2xl border border-[var(--border)] bg-white px-5 py-3">
      <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
        <div className="min-w-[11rem]">
          <h2 className="text-sm font-bold">Focus for {monthLabel(planMonth)}</h2>
          <p className="text-xs text-[var(--text-secondary)]">{hint ?? "What the plan goes after next month"}</p>
        </div>

        <div role="radiogroup" aria-label="Focus" className="flex h-9 overflow-hidden rounded-lg border border-[var(--border)]">
          {FOCUSES.map((option) => (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={choice === option.value}
              title={option.hint}
              onClick={() => {
                setChoice(option.value);
                setSaved(false);
              }}
              className={`border-l border-[var(--border)] px-4 text-sm font-semibold first:border-l-0 ${choice === option.value ? "bg-[var(--brand-navy)] text-white" : "bg-white text-[var(--text-primary)] hover:bg-[var(--background)]"}`}
            >
              {option.label}
            </button>
          ))}
        </div>

        <label className="min-w-[14rem] flex-1 text-xs font-semibold text-[var(--text-secondary)]">
          Topic (watchlist bucket)
          <select
            value={bucketId}
            onChange={(e) => {
              setBucketId(e.target.value);
              setSaved(false);
            }}
            className="mt-1 block h-9 w-full rounded-lg border border-[var(--border)] bg-white px-3 text-sm font-normal text-[var(--text-primary)]"
          >
            <option value="">{buckets.length ? "No bucket chosen" : "No buckets: import the watchlist in Settings"}</option>
            {buckets.map((b) => {
              const r = reach.find((x) => x.id === b.id);
              return (
                <option key={b.id} value={b.id}>
                  {b.name}
                  {choice === "visibility" && r ? ` (${r.reach === "thin" ? "little to move" : `${r.strong} strong, +${Math.round(r.expected_extra_clicks)} clicks`})` : ""}
                </option>
              );
            })}
          </select>
        </label>

        <div className="ml-auto flex items-center gap-3">
          {saved ? <span className="text-sm text-[var(--text-secondary)]">Saved.</span> : null}
          {focus ? (
            <button
              type="button"
              disabled={pending}
              onClick={() =>
                run(
                  () => clearFocusAction(client.id, client.slug, planMonth),
                  () => {
                    setChoice(null);
                    setBucketId("");
                  },
                )
              }
              className="text-sm font-semibold text-red-700 hover:underline disabled:opacity-50"
            >
              Clear
            </button>
          ) : null}
          <button
            type="button"
            disabled={pending || !choice}
            onClick={() => run(() => saveFocusAction(client.id, client.slug, planMonth, choice as string, bucketId || null))}
            className="h-9 rounded-lg bg-[#00a99d] px-4 text-sm font-semibold text-white hover:bg-[var(--brand-teal-hover)] disabled:cursor-not-allowed disabled:hover:bg-[#00a99d]"
          >
            Save focus
          </button>
        </div>
      </div>

      {choice === "visibility" && thinPick ? (
        <p className="mt-3 rounded-lg bg-amber-50 p-3 text-xs text-amber-900">
          {thinPick.name} has almost nothing in reach for Visibility ({thinPick.found} searches, none strong), so it would be a content job.
          {better ? ` ${better.name} has ${better.strong} strong searches (+${Math.round(better.expected_extra_clicks)} clicks).` : ""}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-800">
          {error}
        </p>
      ) : null}
    </section>
  );
}

const aiPts = (n: number | null) => (n == null || n === 0 ? null : `${n > 0 ? "▲" : "▼"} ${Math.abs(Math.round(n * 100))} pts`);

const shortPage = (url: string) => url.replace(/^https?:\/\/[^/]+/, "") || "/";
const signed = (n: number) => `${n > 0 ? "+" : ""}${n.toLocaleString()}`;
const shortDate = (iso: string | null) => (iso ? new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "");

/** What the work shipped earlier did: 28 days before against 28 days after, with no verdict. */
function ShippedWork({ rows }: { rows: ShippedResult[] }) {
  if (rows.length === 0) return null;
  return (
    <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5">
      <h2 className="text-sm font-semibold">Work we shipped: what it did</h2>
      <p className="mt-1 text-xs text-[var(--text-tertiary)]">
        Searches for the topic on that page, the 28 days before it shipped against the 28 days after. A small page moves by chance, so read these as direction, not proof.
      </p>
      <ul className="mt-3 divide-y divide-[var(--border)]">
        {rows.map((r) => (
          <li key={r.task_id} className="py-3 text-sm">
            <div className="font-medium">{r.title}</div>
            <div className="text-xs text-[var(--text-secondary)]">
              “{r.topic}” · {shortPage(r.page)} · shipped {shortDate(r.shipped_on)}
            </div>
            {r.status === "measuring" && r.before ? (
              <p className="mt-1 text-[var(--text-secondary)]">
                Measuring until {shortDate(r.check_on)}. Before: {r.before.clicks.toLocaleString()} clicks, {r.before.impressions.toLocaleString()} impressions
                {r.before.position != null ? `, position ${r.before.position}` : ""}.
              </p>
            ) : null}
            {r.status === "measured" && r.before && r.after && r.change ? (
              <div className="mt-1 grid gap-x-6 gap-y-1 text-[var(--text-secondary)] sm:grid-cols-3">
                <span>
                  Clicks {r.before.clicks.toLocaleString()} → {r.after.clicks.toLocaleString()}{" "}
                  <strong className={r.change.clicks > 0 ? "text-green-700" : r.change.clicks < 0 ? "text-red-700" : ""}>({signed(r.change.clicks)})</strong>
                </span>
                <span>
                  Impressions {r.before.impressions.toLocaleString()} → {r.after.impressions.toLocaleString()}{" "}
                  <strong className={r.change.impressions > 0 ? "text-green-700" : r.change.impressions < 0 ? "text-red-700" : ""}>({signed(r.change.impressions)})</strong>
                </span>
                <span>
                  Position {r.before.position ?? "–"} → {r.after.position ?? "–"}
                  {r.change.position != null ? (
                    <strong className={r.change.position < 0 ? "ml-1 text-green-700" : r.change.position > 0 ? "ml-1 text-red-700" : "ml-1"}>
                      ({signed(r.change.position)}{r.change.position < 0 ? ", better" : r.change.position > 0 ? ", worse" : ""})
                    </strong>
                  ) : null}
                </span>
              </div>
            ) : null}
            {r.status === "measured" && (r.ai_before || r.ai_after) ? (
              <p className="mt-1 text-xs text-[var(--text-secondary)]">
                AI platforms citing the site for this topic: {r.ai_before ? `${r.ai_before.cited} of ${r.ai_before.platforms}` : "no run before"} →{" "}
                {r.ai_after ? `${r.ai_after.cited} of ${r.ai_after.platforms}` : "no run since"}.
              </p>
            ) : null}
            {r.note ? <p className="mt-1 text-xs text-amber-800">{r.note}</p> : null}
            {r.status === "no_baseline" ? <p className="mt-1 text-xs text-[var(--text-tertiary)]">No starting numbers were recorded for this one.</p> : null}
          </li>
        ))}
      </ul>
    </div>
  );
}


const PLATFORM_ORDER = ["ChatGPT", "Claude", "Gemini", "Perplexity"];
const PLATFORM_ICON: Record<string, string> = {
  ChatGPT: "/icons/engines/chatgpt.svg",
  Claude: "/icons/engines/claude.svg",
  Gemini: "/icons/engines/gemini.svg",
  Perplexity: "/icons/engines/perplexity.png",
};
type AiState = "cited" | "named" | "none" | "unasked";
const AI_STATE_LABEL: Record<AiState, string> = { cited: "cited the site", named: "named the brand only", none: "did not show it", unasked: "not asked" };
const AI_STATE_STYLE: Record<AiState, string> = {
  cited: "ring-2 ring-green-600",
  named: "ring-2 ring-amber-500",
  none: "opacity-25 grayscale",
  unasked: "opacity-25 grayscale",
};
type Filter = "all" | "showing" | "not" | "page1" | "ai";

/** One AI platform's logo: green ring cited the site, amber ring named the brand only, faded did not show it. */
function AiLogo({ platform, state }: { platform: string; state: AiState }) {
  return (
    <span
      role="img"
      aria-label={`${platform}: ${AI_STATE_LABEL[state]}`}
      title={`${platform}: ${AI_STATE_LABEL[state]}`}
      className={`inline-flex h-5 w-5 flex-none items-center justify-center rounded-full bg-white ${AI_STATE_STYLE[state]}`}
    >
      <img src={PLATFORM_ICON[platform]} alt="" className="h-3.5 w-3.5 object-contain" />
    </span>
  );
}

/** A count that goes quiet at zero, so the terms with real numbers stand out. */
function Count({ value }: { value: number | null | undefined }) {
  return <span className={`tabular-nums ${value ? "" : "text-[var(--text-tertiary)]"}`}>{num(value)}</span>;
}

function EngineHead({ logo, name }: { logo: string; name: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs font-semibold normal-case text-[var(--text-primary)]">
      <img src={logo} alt="" className="h-4 w-4 object-contain" />
      {name}
    </span>
  );
}

/** The watchlist in Google, Bing and the AI platforms: one line per term, no sideways scrolling. */
function VisibilityPanel({ visibility, prior, href }: { visibility: Visibility; prior: string; href: string }) {
  const [filter, setFilter] = useState<Filter>("all");
  const all = visibility.buckets.flatMap((b) => b.terms);
  const bing = visibility.bing.has_data;
  const inGoogle = (t: VisibilityTerm) => (t.google.impressions.current ?? 0) > 0;
  const inBing = (t: VisibilityTerm) => (t.bing.impressions.current ?? 0) > 0;
  const showing = (t: VisibilityTerm) => inGoogle(t) || inBing(t);
  const pageOne = (t: VisibilityTerm) => t.status.startsWith("Top 3") || t.status.startsWith("Page 1");
  const aiCited = (t: VisibilityTerm) => (t.ai?.cited ?? 0) > 0;
  const keep: Record<Filter, (t: VisibilityTerm) => boolean> = {
    all: () => true,
    showing,
    not: (t) => !showing(t),
    page1: pageOne,
    ai: aiCited,
  };
  const chips: [Filter, string, number][] = [
    ["all", "All", all.length],
    ["showing", "Showing", all.filter(showing).length],
    ["not", "Not showing", all.filter((t) => !showing(t)).length],
    ["page1", "Page one", all.filter(pageOne).length],
    ["ai", "AI cited", all.filter(aiCited).length],
  ];
  const tiles: [string, number][] = [
    ["Showing in Google", all.filter(inGoogle).length],
    ...(bing ? ([["Showing in Bing", all.filter(inBing).length]] as [string, number][]) : []),
    ["On page one", all.filter(pageOne).length],
    ["Cited by AI", all.filter(aiCited).length],
  ];
  const columns = bing ? 10 : 7;
  const group = "border-l border-[var(--border)]";
  return (
    <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold">The watchlist, term by term</h3>
        <a href={href} className="text-xs font-semibold text-[var(--brand-teal)] hover:underline">Open LLM visibility →</a>
      </div>

      {!visibility.has_google_data ? (
        <p className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-800">No Search Console data for these terms yet, so nothing is shown for Google.</p>
      ) : null}

      <dl className={`mt-4 grid grid-cols-2 gap-3 ${bing ? "sm:grid-cols-4" : "sm:grid-cols-3"}`}>
        {tiles.map(([label, n]) => (
          <div key={label} className="rounded-lg border border-[var(--border)] px-4 py-3">
            <dt className="text-xs text-[var(--text-secondary)]">{label}</dt>
            <dd className="mt-0.5 text-xl font-semibold tabular-nums">
              {n} <span className="text-xs font-normal text-[var(--text-tertiary)]">of {all.length}</span>
            </dd>
          </div>
        ))}
      </dl>

      <div className="mt-4 flex flex-wrap gap-2" role="group" aria-label="Filter terms">
        {chips.map(([id, label, n]) => (
          <button
            key={id}
            type="button"
            onClick={() => setFilter(id)}
            aria-pressed={filter === id}
            className={`rounded-full border px-3 py-1 text-xs font-semibold ${filter === id ? "border-[var(--brand-teal)] bg-[var(--brand-teal)] text-white" : "border-[var(--border)]"}`}
          >
            {label} {n}
          </button>
        ))}
      </div>

      <table className="mt-3 w-full table-fixed text-left text-sm">
        {bing ? (
          <colgroup>
            <col style={{ width: "21%" }} />
            <col style={{ width: "7%" }} />
            <col style={{ width: "12%" }} />
            <col style={{ width: "10%" }} />
            <col style={{ width: "6%" }} />
            <col style={{ width: "6%" }} />
            <col style={{ width: "7%" }} />
            <col style={{ width: "6%" }} />
            <col style={{ width: "11%" }} />
            <col style={{ width: "14%" }} />
          </colgroup>
        ) : (
          <colgroup>
            <col style={{ width: "27%" }} />
            <col style={{ width: "9%" }} />
            <col style={{ width: "15%" }} />
            <col style={{ width: "12%" }} />
            <col style={{ width: "8%" }} />
            <col style={{ width: "14%" }} />
            <col style={{ width: "15%" }} />
          </colgroup>
        )}
        <thead className="text-[0.65rem] uppercase text-[var(--text-tertiary)]">
          <tr>
            <th rowSpan={2} className="py-1 pr-2 align-bottom font-medium">Term</th>
            <th rowSpan={2} className="px-1 py-1 text-right align-bottom font-medium">Volume</th>
            <th colSpan={3} className={`${group} px-2 pb-1 pt-1.5 text-left`}><EngineHead logo="/logos/search-console.png" name="Google" /></th>
            {bing ? <th colSpan={3} className={`${group} px-2 pb-1 pt-1.5 text-left`}><EngineHead logo="/logos/bing.png" name="Bing" /></th> : null}
            <th rowSpan={2} className={`${group} px-2 py-1 text-left align-bottom`}><span className="text-xs font-semibold normal-case text-[var(--text-primary)]">AI answers</span></th>
            <th rowSpan={2} className="py-1 pl-2 text-right align-bottom font-medium">Status</th>
          </tr>
          <tr>
            <th className={`${group} px-1 py-1 text-right font-medium`}>Impr.</th>
            <th className="px-1 py-1 text-right font-medium">Position</th>
            <th className="px-1 py-1 text-right font-medium">Clicks</th>
            {bing ? (
              <>
                <th className={`${group} px-1 py-1 text-right font-medium`}>Impr.</th>
                <th className="px-1 py-1 text-right font-medium">Pos.</th>
                <th className="px-1 py-1 text-right font-medium">Clicks</th>
              </>
            ) : null}
          </tr>
        </thead>
        <tbody>
          {visibility.buckets.map((bucket, index) => {
            const terms = bucket.terms.filter(keep[filter]);
            if (terms.length === 0) return null;
            const first = visibility.buckets.slice(0, index).every((b) => b.terms.filter(keep[filter]).length === 0);
            const google = terms.reduce((n, t) => n + (t.google.impressions.current ?? 0), 0);
            const bingTotal = terms.reduce((n, t) => n + (t.bing.impressions.current ?? 0), 0);
            return (
              <Fragment key={bucket.id}>
                {first ? null : (
                  <tr aria-hidden="true">
                    <td colSpan={columns} className="h-6 p-0" />
                  </tr>
                )}
                <tr className="bg-[var(--brand-teal)]/10">
                  <td colSpan={columns} className="border-l-4 border-[var(--brand-teal)] px-3 py-2.5">
                    <span className="text-sm font-bold text-[var(--text-primary)]">{bucket.name}</span>
                    <span className="ml-3 text-xs font-normal text-[var(--text-secondary)]">
                      {terms.length} term{terms.length === 1 ? "" : "s"} · {num(google)} Google impression{google === 1 ? "" : "s"}
                      {bing ? ` · ${num(bingTotal)} Bing impression${bingTotal === 1 ? "" : "s"}` : ""}
                    </span>
                  </td>
                </tr>
                {terms.map((t) => {
                  const fromBing = t.status.endsWith(" (Bing)");
                  const base = t.status.replace(" (Bing)", "");
                  const label = base.replace("Beyond page 2", "Page 3+").replace("Barely showing", "Barely");
                  return (
                    <tr key={t.keyword} className="border-t border-[var(--border)]">
                      <td className="truncate py-1.5 pr-2 font-medium" title={t.prompt ? `${t.keyword}\nAI prompt: ${t.prompt}` : t.keyword}>{t.keyword}</td>
                      <td className="px-1 py-1.5 text-right"><Count value={t.volume} /></td>
                      <td className={`${group} px-1 py-1.5 text-right ${inGoogle(t) ? "" : "text-[var(--text-tertiary)]"}`}><ImpressionsCell pair={t.google.impressions} /></td>
                      <td className="px-1 py-1.5 text-right"><PositionCell pair={t.google.position} /></td>
                      <td className="px-1 py-1.5 text-right"><Count value={t.google.clicks.current} /></td>
                      {bing ? (
                        <>
                          <td className={`${group} px-1 py-1.5 text-right`}><Count value={t.bing.impressions.current ?? 0} /></td>
                          <td className="px-1 py-1.5 text-right tabular-nums">
                            {inBing(t) && t.bing.position.current != null ? t.bing.position.current.toFixed(1) : <span className="text-[var(--text-tertiary)]">–</span>}
                          </td>
                          <td className="px-1 py-1.5 text-right"><Count value={t.bing.clicks.current ?? 0} /></td>
                        </>
                      ) : null}
                      <td className={`${group} px-2 py-1.5`}>
                        {t.ai ? (
                          <span className="inline-flex gap-1.5 align-middle">
                            {PLATFORM_ORDER.map((p) => {
                              const r = t.ai?.by_platform[p];
                              return <AiLogo key={p} platform={p} state={r ? (r.cited ? "cited" : r.named ? "named" : "none") : "unasked"} />;
                            })}
                          </span>
                        ) : (
                          <span className="text-xs text-[var(--text-tertiary)]">{t.prompt ? "–" : "no prompt"}</span>
                        )}
                      </td>
                      <td className="py-1.5 pl-2 text-right">
                        <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-semibold ${STATUS_STYLE[base] ?? STATUS_STYLE["Not showing"]}`}>
                          {label}{fromBing ? " · Bing" : ""}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      {all.filter(keep[filter]).length === 0 ? <p className="mt-3 text-sm text-[var(--text-tertiary)]">No terms match this filter.</p> : null}

      <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-[var(--text-secondary)]">
        <span className="font-semibold">AI answers</span>
        {(["cited", "named", "none"] as AiState[]).map((state) => (
          <span key={state} className="inline-flex items-center gap-1.5">
            <span aria-hidden="true" className={`inline-block h-4 w-4 rounded-full bg-[var(--text-secondary)] ${AI_STATE_STYLE[state]}`} />
            {AI_STATE_LABEL[state].replace(/^./, (c) => c.toUpperCase())}
          </span>
        ))}
        <span className="inline-flex items-center gap-1.5">
          {PLATFORM_ORDER.map((p) => (
            <img key={p} src={PLATFORM_ICON[p]} alt={p} title={p} className="h-3.5 w-3.5 object-contain" />
          ))}
          <span>{PLATFORM_ORDER.join(", ")}</span>
        </span>
      </div>
      <p className="mt-2 text-xs text-[var(--text-tertiary)]">
        Hover a term for its AI prompt. Arrows compare with {prior}. Terms match the exact search, so a longer phrase the site shows for isn&apos;t counted here.
        {" "}{bing ? "Bing reports weekly; a week counts toward the month it starts in." : "No Bing data pulled yet."}
      </p>
    </div>
  );
}

function LockLine({ review, clientId, slug, month }: { review: Review; clientId: string; slug: string; month: string }) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const [error, setError] = useState<string | null>(null);
  const monthName = new Date(`${month}-01T00:00:00`).toLocaleDateString("en-US", { month: "long" });
  const rerun = () => {
    if (!window.confirm("Recalculate this month from the data held now? This replaces the saved review. The old numbers can't be brought back. Nothing is sent.")) return;
    start(async () => {
      setError(null);
      const r = await rerunReviewAction(clientId, slug, month);
      if (r.ok) router.refresh();
      else setError(r.error);
    });
  };
  return (
    <p className="mt-1 text-xs text-[var(--text-secondary)]">
      {review.locked ? (
        <>
          <span className="font-semibold text-green-800">Saved</span> {review.locked_at ? new Date(review.locked_at).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "on an earlier day"}
          {review.locked_by ? ` by ${review.locked_by.split("@")[0]}` : ""}, when all of {monthName}&apos;s data was in
          {review.data_through?.search_console ? ` (Search Console through ${new Date(`${review.data_through.search_console}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" })})` : ""}.
          {" "}The scorecards always show current numbers.{" "}
          <button type="button" onClick={rerun} disabled={pending} className="font-semibold underline disabled:opacity-50">
            {pending ? <><Spinner />Recalculating…</> : "Recalculate from current data"}
          </button>
        </>
      ) : (
        <>
          <span className="font-semibold text-amber-800">Not saved yet.</span> {review.lock_note}
        </>
      )}
      {error ? <span role="alert" className="ml-2 text-red-700">{error}</span> : null}
    </p>
  );
}

export function ReviewScreen({
  client,
  month,
  planMonth,
  review,
  error,
  focus,
  buckets,
  shipped,
}: {
  client: Client;
  month: string;
  planMonth: string;
  review: Review | null;
  error: string | null;
  focus: ClientFocus | null;
  buckets: { id: string; name: string }[];
  shipped: ShippedResult[];
}) {
  const router = useRouter();
  // How much each bucket has in reach is a hint beside the focus choice. It is the slowest part of the page, so it
  // arrives after the review has shown instead of holding it up.
  const [reach, setReach] = useState<BucketOverview[]>([]);
  useEffect(() => {
    let live = true;
    reachAction(client.id, month).then((r) => live && setReach(r));
    return () => {
      live = false;
    };
  }, [client.id, month]);
  // The focus chosen in the bar or by a section's "Focus here" button. It is saved only by Save focus.
  const [choice, setChoice] = useState<FocusValue | null>(focus?.focus ?? null);
  useEffect(() => setChoice(focus?.focus ?? null), [focus, planMonth]);
  const pickFocus = (value: FocusValue) => setChoice(value);
  const prior = review ? monthLabel(review.previous_month).split(" ")[0] : "last month";
  const noun = review?.noun ?? "leads";

  return (
    <section className="@container max-w-6xl">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="font-[family-name:var(--font-display)] text-2xl font-bold">{client.client_name}</h1>
          <p className="mt-1 text-sm text-[var(--text-secondary)]">Monthly review · {monthLabel(month)}</p>
          {review ? <LockLine review={review} clientId={client.id} slug={client.slug} month={month} /> : null}
        </div>
        <input
          type="month"
          value={month}
          aria-label="Month to review"
          onChange={(e) => e.target.value && router.push(`/${client.slug}/review?month=${e.target.value}`)}
          className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-sm"
        />
      </header>

      {error ? (
        <p role="alert" className="mb-6 rounded-lg bg-red-50 p-4 text-sm text-red-800">
          {error}
        </p>
      ) : null}

      <div className="space-y-6">
        {review?.scorecards ? <Band data={review.scorecards} lines={review.summary} /> : null}
        {review?.work && review.work.parts > 0 ? (
          <p className="rounded-xl border border-[var(--border)] bg-[var(--surface)] px-5 py-3 text-sm">
            <span className="font-semibold">Work approved for {monthLabel(review.work.month)}:</span> {review.work.done} of {review.work.parts} parts done
            {review.work.seen_live ? `, ${review.work.seen_live} seen live on the page` : ""}.{" "}
            <Link href={`/${client.slug}/annotations`} className="font-semibold text-[var(--brand-teal)] hover:underline">See them measured in Annotations</Link>
          </p>
        ) : null}

        <FocusPanel key={planMonth} client={client} planMonth={planMonth} focus={focus} buckets={buckets} reach={reach} choice={choice} setChoice={setChoice} />

        {review ? (
          <>
            {!review.has_search_data ? (
              <div className="rounded-xl border border-dashed border-[var(--border)] p-4 text-sm text-[var(--text-secondary)]">
                No Search Console data for {monthLabel(month)}. Pull it from Settings → Connections once GSC is connected.
              </div>
            ) : null}

            {review.scorecards ? (
              <>
                <section aria-label="Visibility">
                  <SectionHead kind="visibility" title="Visibility" read={review.scorecards.reads?.visibility} active={choice === "visibility"} onFocus={() => pickFocus("visibility")} />
                  <VisibilityCards review={review} cards={review.scorecards} />
                  {review.visibility ? <div className="mt-3"><VisibilityPanel visibility={review.visibility} prior={prior} href={`/${client.slug}/llm`} /></div> : null}
                </section>

                <section aria-label="Traffic">
                  <SectionHead kind="traffic" title="Traffic" read={review.scorecards.reads?.traffic} active={choice === "traffic"} onFocus={() => pickFocus("traffic")} />
                  <TrafficCards review={review} cards={review.scorecards} />
                  <div className="mt-3 grid gap-3 @2xl:grid-cols-[3fr_2fr]">
                    <div className="rounded-2xl border border-[var(--border)] bg-white p-4">
                      <h3 className="text-sm font-semibold">Where visits came from</h3>
                      <table className="mt-2 w-full text-left text-sm">
                        <thead className="text-[0.65rem] uppercase tracking-wider text-[var(--text-tertiary)]">
                          <tr>
                            <th className="py-1 font-semibold">Channel</th>
                            <th className="py-1 text-right font-semibold">Sessions</th>
                            <th className="py-1 text-right font-semibold">{noun}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {[...review.channels]
                            .sort((a, b) => b.sessions - a.sessions)
                            .slice(0, 6)
                            .map((c) => (
                              <tr key={c.label} className="border-t border-[var(--border)]">
                                <td className="py-1.5">{c.label}</td>
                                <td className="py-1.5 text-right tabular-nums">{num(c.sessions)}</td>
                                <td className="py-1.5 text-right tabular-nums">{num(c.conversions)}</td>
                              </tr>
                            ))}
                        </tbody>
                      </table>
                      {review.services.rows[0] ? (
                        <p className="mt-2 text-xs text-[var(--text-tertiary)]">
                          OrganicIQ channels (organic, AI, direct, referral): {num(review.services.rows[0].sessions.current)} sessions, {num(review.services.rows[0].lead_events.current)} conversion events.
                        </p>
                      ) : null}
                      {review.services.settings?.ad_accelerator ? (
                        <p className="mt-1 text-xs text-[var(--text-tertiary)]">Paid sessions come from Google Analytics. Ad spend and campaign data are not connected yet.</p>
                      ) : null}
                    </div>
                    <div className="rounded-2xl border border-[var(--border)] bg-white p-4">
                      <h3 className="text-sm font-semibold">Top pages</h3>
                      <table className="mt-2 w-full text-left text-sm">
                        <thead className="text-[0.65rem] uppercase tracking-wider text-[var(--text-tertiary)]">
                          <tr>
                            <th className="py-1 font-semibold">Page</th>
                            <th className="py-1 text-right font-semibold">Sessions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {review.top_pages.map((p) => (
                            <tr key={p.page} className="border-t border-[var(--border)]">
                              <td className="max-w-[14rem] truncate py-1.5" title={p.page}>{p.page.replace(/^https?:\/\/[^/]+/, "") || "/"}</td>
                              <td className="py-1.5 text-right tabular-nums">{num(p.sessions)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </section>

                <section aria-label="Leads">
                  <SectionHead kind="leads" title="Leads" read={review.scorecards.reads?.conversions} active={choice === "leads"} onFocus={() => pickFocus("leads")} />
                  <LeadsCards review={review} cards={review.scorecards} />
                  {review.revenue?.status === "unavailable" ? <p className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-800">Revenue: {review.revenue.reason}</p> : null}
                  {review.goal.period_goal ? (
                    <div className="mt-3 rounded-2xl border border-[var(--border)] bg-white p-4">
                      <div className="flex items-baseline justify-between">
                        <h3 className="text-sm font-semibold">Against the goal</h3>
                        <span className="text-sm tabular-nums">
                          {num(review.conversions.current)} of {num(review.goal.period_goal)} {noun}
                          {review.goal.progress_pct != null ? ` (${review.goal.progress_pct.toFixed(0)}%)` : ""}
                        </span>
                      </div>
                      <div className="mt-2 h-2 rounded bg-[var(--border)]">
                        <div className={`h-2 rounded ${(review.goal.progress_pct ?? 0) >= 100 ? "bg-green-600" : "bg-[var(--brand-teal)]"}`} style={{ width: `${Math.min(100, review.goal.progress_pct ?? 0)}%` }} />
                      </div>
                      <p className="mt-2 text-xs text-[var(--text-secondary)]">
                        {review.goal.checkpoint ? `${review.goal.checkpoint.month}-month checkpoint (due ${review.goal.checkpoint.due}): ${num(review.goal.checkpoint.projected)} a month. ` : ""}
                        {review.goal.final_goal ? `12-month goal: ${num(review.goal.final_goal)} a month. ` : ""}
                        {review.goal.baseline_version ? `From baseline version ${review.goal.baseline_version}.` : ""}
                      </p>
                    </div>
                  ) : (
                    <p className="mt-3 rounded-lg bg-[var(--bg)] p-3 text-sm text-[var(--text-secondary)]">No goal yet: lock a baseline in Settings → Baseline &amp; goals.</p>
                  )}
                </section>
              </>
            ) : null}

            <ShippedWork rows={shipped} />
          </>
        ) : null}
      </div>
    </section>
  );
}
