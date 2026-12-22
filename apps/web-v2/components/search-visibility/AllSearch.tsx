"use client";

import Link from "next/link";
import { type ReactNode, useEffect, useState } from "react";

import { allTermsAction } from "@/app/(app)/[clientSlug]/search-visibility/actions";
import type { Client } from "@/lib/api";
import type { Sv, SvAllTerm, SvAllTotals, SvBehind } from "@/lib/search-visibility";

const GREY = "#7a838c";
const UP = "#00857b";
const DOWN = "oklch(0.52 0.17 25)";

const num = (n: number) => n.toLocaleString("en-US");
const short = (iso: string | null) =>
  iso ? new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";

/** How a figure moved against the period before: a percent for clicks and impressions, a count for terms. */
function change(now: number | null, before: number | null, { pct = false, lowerIsBetter = false } = {}): { text: string; color: string } {
  if (now == null || before == null) return { text: "", color: GREY };
  const diff = +(now - before).toFixed(1);
  if (diff === 0) return { text: "flat", color: GREY };
  if (pct && before === 0) return { text: "new", color: UP };
  const better = lowerIsBetter ? diff < 0 : diff > 0;
  const size = pct ? `${Math.abs(Math.round((diff / before) * 100))}%` : num(Math.abs(diff));
  return { text: `${diff > 0 ? "▲" : "▼"} ${size}`, color: better ? UP : DOWN };
}

function Logo({ engine }: { engine: "google" | "bing" }) {
  return <img src={engine === "google" ? "/logos/search-console.png" : "/logos/bing.png"} alt="" className="h-3.5 w-3.5 flex-none object-contain" />;
}

type Field = "clicks" | "impressions" | "terms" | "page_one";

function Tile({ label, note, field, data, hasGsc, hasBing }: { label: string; note: string; field: Field; data: Sv["all_search"]; hasGsc: boolean; hasBing: boolean }) {
  const pct = field === "clicks" || field === "impressions";
  const rows = [
    { engine: "google" as const, name: "Google", on: hasGsc, pair: data.google },
    { engine: "bing" as const, name: "Bing", on: hasBing, pair: data.bing },
  ];
  return (
    <div className="flex flex-col gap-1.5 rounded-xl border border-[#ececec] bg-white px-4 py-3">
      <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
        {label}
        <span tabIndex={0} role="img" aria-label={note} title={note} className="inline-flex h-3.5 w-3.5 cursor-help items-center justify-center rounded-full border border-[#c5cdd2] text-[9px] font-bold normal-case tracking-normal text-[#7a838c]">
          i
        </span>
      </div>
      <div className="space-y-0.5">
        {rows.map((r) => {
          const delta = r.on ? change(r.pair.now[field], r.pair.before[field], { pct }) : { text: "", color: GREY };
          return (
            <div key={r.engine} className="flex items-baseline gap-2">
              <span className="inline-flex w-16 flex-none items-center gap-1.5 self-center text-xs font-semibold text-[#4a5560]">
                <Logo engine={r.engine} />
                {r.name}
              </span>
              <span className="font-[var(--font-heading)] text-[20px] font-bold leading-tight text-[#0a0c0f] tabular-nums">
                {r.on ? num(r.pair.now[field]) : "—"}
              </span>
              <span className="text-xs font-semibold tabular-nums" style={{ color: delta.color }}>
                {delta.text}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

const SCOPE_LABEL: Record<SvBehind["scope"], string> = {
  all: "all terms",
  brand: "brand terms",
  non_brand: "non-brand terms",
  watched: "watched terms",
  unwatched: "terms you don't watch",
};
const METRIC_LABEL: Record<SvBehind["metric"], string> = {
  clicks: "with clicks",
  impressions: "by impressions",
  terms: "showing",
  page_one: "on page one",
};

function TermsBehind({
  client,
  from,
  to,
  behind,
  onClose,
  onAdd,
}: {
  client: Client;
  from: string;
  to: string;
  behind: SvBehind;
  onClose: () => void;
  onAdd: (query: string) => Promise<boolean>;
}) {
  const [rows, setRows] = useState<SvAllTerm[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [find, setFind] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [added, setAdded] = useState<Record<string, boolean>>({});

  useEffect(() => {
    let alive = true;
    setRows(null);
    setError(null);
    allTermsAction(client.id, from, to, behind).then((res) => {
      if (!alive) return;
      if (res.ok) {
        setRows(res.result.terms);
        setTotal(res.result.total);
      } else {
        setError(res.error);
      }
    });
    return () => {
      alive = false;
    };
  }, [client.id, from, to, behind.engine, behind.scope, behind.metric]);

  const q = find.trim().toLowerCase();
  const shown = (rows ?? []).filter((r) => !q || r.query.includes(q));
  const cols = "grid grid-cols-[minmax(0,1fr)_72px_96px_72px_84px] items-center gap-2";

  return (
    <div className="rounded-xl border border-[#c6f2ed] bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">
            <Logo engine={behind.engine} />
            {behind.engine === "google" ? "Google" : "Bing"}: {SCOPE_LABEL[behind.scope]} {METRIC_LABEL[behind.metric]}
          </div>
          <div className="text-xs text-[#7a838c]">
            {rows == null && !error
              ? "Reading the terms…"
              : total > shown.length && !q
                ? `The first ${num(shown.length)} of ${num(total)} terms, biggest first`
                : `${num(shown.length)} term${shown.length === 1 ? "" : "s"}`}
          </div>
        </div>
        <div className="flex items-center gap-2">
          <input
            type="search"
            value={find}
            onChange={(e) => setFind(e.target.value)}
            placeholder="Find a term"
            aria-label="Find a term in this list"
            className="rounded-full border border-[#e3e6e8] px-3 py-1 text-xs text-[#171a22] placeholder:text-[#7a838c] focus:outline-none"
          />
          <button type="button" onClick={onClose} className="cursor-pointer rounded-full border border-[#d3d7d9] px-3 py-1 text-xs font-semibold text-[#223540] hover:bg-[#f1f3f4]">
            Close
          </button>
        </div>
      </div>

      {error ? (
        <p role="alert" className="mt-3 rounded-lg bg-red-50 p-2.5 text-[13px] text-red-800">
          {error}
        </p>
      ) : rows != null ? (
        <div className="mt-3">
          <div className={`${cols} border-b border-[#eef0f1] py-1.5 text-[10px] font-bold uppercase tracking-[0.1em] text-[#909a9f]`}>
            <span>Term</span>
            <span className="text-right">Clicks</span>
            <span className="text-right">Impressions</span>
            <span className="text-right">Position</span>
            <span />
          </div>
          <div className="max-h-[360px] overflow-y-auto">
            {shown.length === 0 ? (
              <div className="py-6 text-center text-[13px] text-[#7a838c]">No terms match.</div>
            ) : (
              shown.map((r) => {
                const isAdded = r.watched || added[r.query];
                return (
                  <div key={r.query} className={`${cols} border-b border-[#f1f2f3] py-2 text-[13px] last:border-b-0`}>
                    <span className="flex min-w-0 items-center gap-1.5">
                      <span className="truncate font-semibold text-[#0a0c0f]">{r.query}</span>
                      {r.brand ? <span className="flex-none rounded-full bg-[#f1f3f4] px-1.5 text-[10px] font-bold text-[#4a5560]">Brand</span> : null}
                    </span>
                    <span className="text-right tabular-nums text-[#171a22]">{num(r.clicks)}</span>
                    <span className="text-right tabular-nums text-[#4a5560]">{num(r.impressions)}</span>
                    <span className="text-right tabular-nums text-[#4a5560]">{r.position != null ? `#${r.position.toFixed(1)}` : "—"}</span>
                    {isAdded ? (
                      <span className="justify-self-end rounded-full bg-[#e6f7f5] px-2.5 py-1 text-[11px] font-semibold text-[#00665f]">Watched</span>
                    ) : r.brand ? (
                      <span />
                    ) : (
                      <button
                        type="button"
                        disabled={busy === r.query}
                        onClick={async () => {
                          setBusy(r.query);
                          const ok = await onAdd(r.query);
                          setBusy(null);
                          if (ok) setAdded((prev) => ({ ...prev, [r.query]: true }));
                        }}
                        className="cursor-pointer justify-self-end rounded-full bg-[#223540] px-2.5 py-1 text-[11px] font-semibold text-white hover:opacity-90"
                      >
                        {busy === r.query ? "…" : "Watch"}
                      </button>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** Every search the site showed for in Google and Bing, side by side, and how much of it the watchlist covers. */
export function AllSearch({
  client,
  from,
  to,
  data,
  hasGsc,
  chart,
  onAdd,
}: {
  client: Client;
  from: string;
  to: string;
  data: Sv;
  hasGsc: boolean;
  chart: ReactNode;
  onAdd: (query: string) => Promise<boolean>;
}) {
  const [behind, setBehind] = useState<SvBehind | null>(null);
  const all = data.all_search;
  const hasBing = data.sources.has_bing;
  const g = all.google;
  const unlisted = g.site_totals ? g.now.clicks - (g.now.listed_clicks ?? g.now.clicks) : 0;

  const lines: { key: string; name: ReactNode; engine: SvBehind["engine"]; scope: SvBehind["scope"]; on: boolean; now: SvAllTotals; before: SvAllTotals; sub: boolean }[] = [
    { key: "google", name: <><Logo engine="google" /> Google</>, engine: "google", scope: "all", on: hasGsc, now: g.now, before: g.before, sub: false },
    { key: "brand", name: "Brand", engine: "google", scope: "brand", on: hasGsc, now: g.brand.now, before: g.brand.before, sub: true },
    { key: "non_brand", name: "Non-brand", engine: "google", scope: "non_brand", on: hasGsc, now: g.non_brand.now, before: g.non_brand.before, sub: true },
    { key: "bing", name: <><Logo engine="bing" /> Bing</>, engine: "bing", scope: "all", on: hasBing, now: all.bing.now, before: all.bing.before, sub: false },
  ];
  const cols = "grid grid-cols-[minmax(0,1.2fr)_repeat(5,minmax(0,1fr))] items-baseline gap-3";
  const fields: { field: Field; label: string; pct: boolean }[] = [
    { field: "clicks", label: "Clicks", pct: true },
    { field: "impressions", label: "Impressions", pct: true },
    { field: "terms", label: "Terms", pct: false },
    { field: "page_one", label: "Page one", pct: false },
  ];

  const w = all.watchlist;
  const share = (part: number, whole: number) => (whole > 0 ? ` (${((part / whole) * 100).toFixed(part / whole < 0.1 ? 1 : 0)}%)` : "");

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-baseline gap-x-2.5">
        <h2 className="font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">All search</h2>
        <p className="text-xs text-[#7a838c]">Watched or not, against the period before</p>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Tile label="Clicks" note="Visits from search results" field="clicks" data={all} hasGsc={hasGsc} hasBing={hasBing} />
        <Tile label="Impressions" note="Times the site was shown" field="impressions" data={all} hasGsc={hasGsc} hasBing={hasBing} />
        <Tile label="Terms showing" note="Different searches with impressions" field="terms" data={all} hasGsc={hasGsc} hasBing={hasBing} />
        <Tile label="On page one" note="Terms at position 10 or better" field="page_one" data={all} hasGsc={hasGsc} hasBing={hasBing} />
      </div>

      {chart}

      <div className="overflow-x-auto rounded-xl border border-[#ececec] bg-white p-4">
        <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
          <div className="font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">Performance by engine</div>
          <span className="text-xs text-[#7a838c]">Click a number to see the terms behind it.</span>
        </div>
        <div className="min-w-[720px]">
          <div className={`${cols} border-b border-[#eef0f1] py-1.5 text-[10px] font-bold uppercase tracking-[0.1em] text-[#909a9f]`}>
            <span>Engine</span>
            {fields.map((f) => (
              <span key={f.field}>{f.label}</span>
            ))}
            <span>Avg position</span>
          </div>
          {lines.map((l) => {
            const pos = change(l.now.position, l.before.position, { lowerIsBetter: true });
            return (
              <div key={l.key} className={`${cols} border-b border-[#f1f2f3] py-2.5 text-[13px] last:border-b-0 ${l.sub ? "bg-[#fbfbfb]" : ""}`}>
                <span className={`flex items-center gap-2 ${l.sub ? "pl-6 text-[#4a5560]" : "font-semibold text-[#0a0c0f]"}`}>{l.name}</span>
                {fields.map((f) => {
                  const delta = l.on ? change(l.now[f.field], l.before[f.field], { pct: f.pct }) : { text: "", color: GREY };
                  const active = behind?.engine === l.engine && behind.scope === l.scope && behind.metric === f.field;
                  return (
                    <span key={f.field} className="tabular-nums">
                      {l.on ? (
                        <button
                          type="button"
                          onClick={() => setBehind(active ? null : { engine: l.engine, scope: l.scope, metric: f.field })}
                          aria-pressed={active}
                          title="See the terms behind this number"
                          className={`cursor-pointer rounded px-1 -mx-1 font-bold underline decoration-[#c5cdd2] decoration-dotted underline-offset-4 hover:bg-[#e6f7f5] hover:text-[#00665f] ${
                            active ? "bg-[#e6f7f5] text-[#00665f]" : "text-[#0a0c0f]"
                          }`}
                        >
                          {num(l.now[f.field])}
                        </button>
                      ) : (
                        <strong className="text-[#0a0c0f]">—</strong>
                      )}{" "}
                      <span className="text-xs" style={{ color: delta.color }}>
                        {delta.text}
                      </span>
                    </span>
                  );
                })}
                <span className="tabular-nums">
                  <strong className="text-[#0a0c0f]">{l.on && l.now.position != null ? `#${l.now.position.toFixed(1)}` : "—"}</strong>{" "}
                  <span className="text-xs" style={{ color: pos.color }}>
                    {l.on ? pos.text : ""}
                  </span>
                </span>
              </div>
            );
          })}
        </div>
        <div className="mt-3 space-y-1 text-xs text-[#7a838c]">
          <p>
            {hasGsc
              ? `Google: Search Console, through ${short(data.sources.google_through)}. `
              : "Google: Search Console is not connected. "}
            {hasGsc && !g.site_totals ? "Clicks and impressions are added up from the searches Google lists. " : ""}
            {unlisted > 0
              ? `${num(unlisted)} of the clicks came from searches Google does not list, so Brand and Non-brand add up to less than the Google line. `
              : ""}
            {hasBing
              ? `Bing: Bing Webmaster reports by the week, so its figures cover ${short(all.bing.from)} to ${short(all.bing.to)}. `
              : "Bing: no Bing Webmaster data."}
            {hasBing && hasGsc && g.site_totals
              ? `Bing has no site total, so its clicks and impressions are added up from the searches it lists, while Google's are the site's totals: not the same basis. On Bing's basis Google had ${num(g.now.listed_clicks ?? g.now.clicks)} clicks and ${num(g.now.listed_impressions ?? g.now.impressions)} impressions.`
              : ""}
          </p>
          <p>
            A term counts as on page one only with 10 or more impressions behind its position. Brand searches contain{" "}
            {all.brand_words.length ? all.brand_words.map((b) => `“${b}”`).join(", ") : "the client's name"} (
            <Link href={`/${client.slug}/settings`} className="font-semibold text-[#00857b] hover:underline">
              change in Client settings
            </Link>
            ).
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#c6f2ed] bg-[#f2fbfa] px-4 py-3">
        <p className="text-[13px] text-[#171a22]">
          <strong className="text-[#0a0c0f]">Watchlist share.</strong> Your {num(w.terms)} watched term{w.terms === 1 ? "" : "s"} bring{" "}
          {hasGsc ? (
            <>
              <strong>
                {num(w.google.clicks)} of {num(g.now.clicks)}
              </strong>{" "}
              Google clicks{share(w.google.clicks, g.now.clicks)} and{" "}
              <strong>
                {num(w.google.page_one)} of {num(g.now.page_one)}
              </strong>{" "}
              page-one terms
            </>
          ) : (
            "no Google figures yet"
          )}
          {hasBing ? (
            <>
              . In Bing:{" "}
              <strong>
                {num(w.bing.clicks)} of {num(all.bing.now.clicks)}
              </strong>{" "}
              clicks and{" "}
              <strong>
                {num(w.bing.page_one)} of {num(all.bing.now.page_one)}
              </strong>{" "}
              page-one terms.
            </>
          ) : (
            "."
          )}
        </p>
        {hasGsc ? (
          <button
            type="button"
            onClick={() => setBehind({ engine: "google", scope: "unwatched", metric: "clicks" })}
            className="flex-none cursor-pointer rounded-full border border-[#00a99d] bg-white px-3.5 py-1.5 text-xs font-semibold text-[#00665f] hover:bg-[#e6f7f5]"
          >
            Show unwatched terms with clicks
          </button>
        ) : null}
      </div>

      {behind ? (
        <TermsBehind client={client} from={from} to={to} behind={behind} onClose={() => setBehind(null)} onAdd={onAdd} />
      ) : null}
    </div>
  );
}
