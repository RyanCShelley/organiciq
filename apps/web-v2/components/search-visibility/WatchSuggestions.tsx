"use client";

import { useEffect, useRef, useState } from "react";

import {
  decideSuggestionAction,
  refreshSuggestionsAction,
  suggestionsAction,
} from "@/app/(app)/[clientSlug]/search-visibility/actions";
import type { Client } from "@/lib/api";
import type { SvEngineNumbers, SvSuggestion, SvSuggestions } from "@/lib/search-visibility";

const num = (n: number) => n.toLocaleString("en-US");

function Numbers({ engine, n }: { engine: "google" | "bing"; n: SvEngineNumbers | null }) {
  const logo = engine === "google" ? "/logos/search-console.png" : "/logos/bing.png";
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap text-xs tabular-nums ${n ? "text-[#4a5560]" : "text-[#b4bcc2]"}`}>
      <img src={logo} alt={engine === "google" ? "Google" : "Bing"} className={`h-3.5 w-3.5 object-contain ${n ? "" : "opacity-40 grayscale"}`} />
      {n ? (
        <>
          <strong className="text-[#0a0c0f]">{num(n.clicks)}</strong> clicks · {num(n.impressions)} impr.
          {n.position != null ? ` · #${n.position.toFixed(1)}` : ""}
        </>
      ) : (
        "not showing"
      )}
    </span>
  );
}

/** Unwatched searches worth watching: picked by the numbers, worded by a model, decided here. */
export function WatchSuggestions({ client, hasData, onChanged }: { client: Client; hasData: boolean; onChanged: () => void }) {
  const [data, setData] = useState<SvSuggestions | null>(null);
  const [building, setBuilding] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const asked = useRef(false);

  const rebuild = async () => {
    setBuilding(true);
    setError(null);
    const res = await refreshSuggestionsAction(client.id);
    setBuilding(false);
    if (res.ok) setData(res.result);
    else setError(res.error);
  };

  useEffect(() => {
    if (!hasData || asked.current) return;
    asked.current = true;
    suggestionsAction(client.id).then((res) => {
      if (!res.ok) {
        setError(res.error);
        return;
      }
      setData(res.result);
      // Older than a month, or never built: build it now, once, without holding up the page.
      if (res.result.stale) void rebuild();
    });
  }, [client.id, hasData]);

  const decide = async (s: SvSuggestion, action: "add" | "swap" | "skip") => {
    setBusy(`${s.id}:${action}`);
    setError(null);
    const res = await decideSuggestionAction(client.id, s.id, action, client.slug);
    setBusy(null);
    if (!res.ok) {
      setError(res.error);
      return;
    }
    setData(res.result);
    if (action !== "skip") onChanged();
  };

  const built = data?.generated_at
    ? new Date(data.generated_at).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })
    : null;
  const rows = data?.suggestions ?? [];

  return (
    <div className="rounded-xl border border-[#ececec] bg-white p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="font-[var(--font-heading)] text-lg font-bold text-[#0a0c0f]">Terms worth watching instead</h2>
          <p className="text-[13px] text-[#4a5560]">
            Real searches from the last {data?.window_days ?? 90} days that the site shows for and you don&apos;t watch.
            {built ? ` Last built ${built}.` : ""}
          </p>
        </div>
        {hasData ? (
          <button
            type="button"
            disabled={building}
            onClick={rebuild}
            className="flex-none cursor-pointer rounded-full border border-[#d3d7d9] bg-white px-3.5 py-1.5 text-xs font-semibold text-[#223540] hover:bg-[#e6f7f5] disabled:cursor-default disabled:opacity-60"
          >
            {building ? "Finding terms…" : "Refresh"}
          </button>
        ) : null}
      </div>

      {error ? (
        <p role="alert" className="mt-3 rounded-lg bg-red-50 p-2.5 text-[13px] text-red-800">
          {error}
        </p>
      ) : null}

      {!hasData ? (
        <p className="py-3 text-[13px] text-[#7a838c]">Needs Search Console or Bing Webmaster. Suggestions appear once one is connected.</p>
      ) : data == null && !error ? (
        <p className="py-3 text-[13px] text-[#7a838c]">Reading the suggestions…</p>
      ) : rows.length === 0 ? (
        <p className="py-3 text-[13px] text-[#7a838c]">
          {building ? "Looking through the searches you don't watch…" : "No unwatched searches stand out right now."}
        </p>
      ) : (
        <div className={`mt-2 ${building ? "opacity-60" : ""}`}>
          {rows.map((s) => {
            const working = busy?.startsWith(`${s.id}:`) ?? false;
            return (
              <div key={s.id} className="grid grid-cols-1 gap-x-4 gap-y-2 border-b border-[#f1f2f3] py-3 last:border-b-0 lg:grid-cols-[minmax(0,1fr)_auto]">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[14px] font-bold text-[#0a0c0f]">{s.term}</span>
                    {s.topic ? (
                      <span className="rounded-full bg-[#f1f3f4] px-2 py-0.5 text-[10px] font-bold text-[#4a5560]">Topic: {s.topic}</span>
                    ) : null}
                  </div>
                  <p className="mt-0.5 text-[13px] text-[#4a5560]">{s.reason}</p>
                  <div className="mt-1.5 flex flex-wrap gap-x-5 gap-y-1">
                    <Numbers engine="google" n={s.google} />
                    <Numbers engine="bing" n={s.bing} />
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 lg:justify-end">
                  {s.swap ? (
                    <button
                      type="button"
                      disabled={working}
                      onClick={() => decide(s, "swap")}
                      title={`Watch this term and stop watching “${s.swap.term}”, which has shown nowhere in ${data?.window_days ?? 90} days. Its past figures are kept.`}
                      className="max-w-[260px] cursor-pointer truncate rounded-full bg-[#223540] px-3 py-1.5 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-60"
                    >
                      {busy === `${s.id}:swap` ? "Swapping…" : `Swap for “${s.swap.term}”`}
                    </button>
                  ) : null}
                  <button
                    type="button"
                    disabled={working}
                    onClick={() => decide(s, "add")}
                    className={`cursor-pointer rounded-full px-3 py-1.5 text-xs font-semibold disabled:opacity-60 ${
                      s.swap ? "border border-[#d3d7d9] bg-white text-[#223540] hover:bg-[#e6f7f5]" : "bg-[#223540] text-white hover:opacity-90"
                    }`}
                  >
                    {busy === `${s.id}:add` ? "Adding…" : "Add"}
                  </button>
                  <button
                    type="button"
                    disabled={working}
                    onClick={() => decide(s, "skip")}
                    title="Don't offer this term again"
                    className="cursor-pointer rounded-full px-3 py-1.5 text-xs font-semibold text-[#4a5560] hover:bg-[#f1f3f4] disabled:opacity-60"
                  >
                    Skip
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {data ? (
        <p className="mt-2 text-xs text-[#7a838c]">
          The searches and figures come from Search Console and Bing.{" "}
          {data.ai_available
            ? "AI writes the reason, suggests the topic, and pairs a term with a watched one that has stopped showing."
            : "No AI key is set on this install, so the reasons come from the numbers and no swaps are offered."}
          {data.skipped > 0 ? ` ${num(data.skipped)} skipped term${data.skipped === 1 ? "" : "s"} won't be offered again.` : ""}
        </p>
      ) : null}
    </div>
  );
}
