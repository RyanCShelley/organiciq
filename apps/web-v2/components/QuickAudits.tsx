"use client";

import { useEffect, useRef, useState, useTransition } from "react";

import { checkPageAction, storedPageCheckAction } from "@/app/(app)/[clientSlug]/site-health/actions";
import { PageCheckPane } from "@/components/PageCheck";
import type { Client } from "@/lib/api";
import type { PageCheck, PageCheckSummary } from "@/lib/site-health";

const shortPath = (url: string) => url.replace(/^https?:\/\/[^/]+/, "") || "/";
const day = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

/** Quick audits: read one page of the client's site now, without crawling the rest. Each read is kept apart from the crawl and its scores. */
export function QuickAudits({
  client,
  checks,
  open,
  error,
  address,
  runNow,
}: {
  client: Client;
  checks: PageCheckSummary[];
  open: PageCheck | null;
  error: string | null;
  address: string;
  runNow: boolean;
}) {
  const [typed, setTyped] = useState(address);
  const [list, setList] = useState<PageCheckSummary[]>(checks);
  const [current, setCurrent] = useState<PageCheck | null>(open);
  const [problem, setProblem] = useState<string | null>(error);
  const [reading, setReading] = useState<string | null>(null);
  const [pending, start] = useTransition();

  const check = (target: string) => {
    const value = target.trim();
    if (!value) return;
    setProblem(null);
    setReading(value);
    start(async () => {
      const res = await checkPageAction(client.id, value);
      setReading(null);
      if (!res.ok) {
        setProblem(res.error);
        return;
      }
      const c = res.value;
      setCurrent(c);
      setTyped("");
      setList((rows) => [
        { url: c.url, normalized_url: c.normalized_url, checked_at: c.checked_at, checked_by: c.checked_by, was_read: c.read.ok, seo_count: c.counts.seo, geo_count: c.counts.geo, seo_score: c.scores?.seo?.score ?? null, geo_score: c.scores?.geo?.score ?? null },
        ...rows.filter((x) => x.normalized_url !== c.normalized_url),
      ]);
      // Keep the address bar on the page being looked at, without the instruction to read it again on reload.
      window.history.replaceState(null, "", `/${client.slug}/quick-audits?page=${encodeURIComponent(c.normalized_url)}`);
    });
  };

  const show = (target: string) => {
    setProblem(null);
    start(async () => {
      const res = await storedPageCheckAction(client.id, target);
      if (!res.ok) setProblem(res.error);
      else if (res.value) {
        setCurrent(res.value);
        window.history.replaceState(null, "", `/${client.slug}/quick-audits?page=${encodeURIComponent(res.value.normalized_url)}`);
      }
    });
  };

  // Arriving from another screen's "Check this page now": read the page once, straight away.
  const ran = useRef(false);
  useEffect(() => {
    if (runNow && !ran.current) {
      ran.current = true;
      check(address);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <section className="-m-8 flex min-h-[calc(100vh-3.5rem)] flex-col bg-[#f6f7f7] lg:h-[calc(100vh-3.5rem)] lg:overflow-hidden">
      <header className="flex-none space-y-3 border-b border-[#e8e8e8] bg-white px-6 py-4">
        <div>
          <h1 className="font-[var(--font-heading)] text-2xl font-bold text-[#0a0c0f]">Quick audits</h1>
          <p className="mt-0.5 text-[13px] text-[#4a5560]">
            Check one page now, for a page just launched or just changed. The page is read live and the rest of the site is not crawled again.
          </p>
        </div>
        <form
          className="flex max-w-3xl flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            check(typed);
          }}
        >
          <input
            type="text"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder={`Page address, for example /compare/ or https://${client.domain}/compare/`}
            aria-label="Page address"
            className="min-w-[260px] flex-1 rounded-[10px] border border-[#e3e6e8] bg-white px-3 py-2 text-[13px] text-[#171a22] placeholder:text-[#7a838c] focus:border-[#00a99d] focus:outline-none"
          />
          <button
            type="submit"
            disabled={pending || !typed.trim()}
            className="flex-none cursor-pointer rounded-full bg-[#223540] px-4 py-2 text-[13px] font-semibold text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {reading ? "Reading the page…" : "Check this page now"}
          </button>
        </form>
        {problem ? (
          <p role="alert" className="text-[13px] font-semibold text-red-700">
            {problem}
          </p>
        ) : null}
      </header>

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <aside className="flex w-full flex-none flex-col border-b border-[#e8e8e8] bg-white lg:w-[340px] lg:border-b-0 lg:border-r">
          <div className="px-4 pt-3 pb-1 text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">Pages checked · {list.length}</div>
          <div className="flex-1 overflow-y-auto">
            {list.length === 0 ? (
              <div className="px-4 py-4 text-[13px] text-[#4a5560]">No page has been checked yet.</div>
            ) : (
              list.map((c) => {
                const selected = current?.normalized_url === c.normalized_url;
                const n = c.seo_count + c.geo_count;
                return (
                  <button
                    key={c.normalized_url}
                    type="button"
                    onClick={() => show(c.normalized_url)}
                    style={selected ? { boxShadow: "inset 3px 0 0 #00a99d" } : undefined}
                    className={`flex w-full cursor-pointer items-center gap-3 border-b border-[#f1f2f3] px-4 py-[11px] text-left transition-colors ${
                      selected ? "bg-[#eef8f7]" : "bg-white hover:bg-[#f8f8f8]"
                    }`}
                  >
                    <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                      <div className="truncate text-[13px] font-semibold text-[#0a0c0f]">{shortPath(c.url)}</div>
                      <div className="text-[11px] text-[#7a838c]">
                        Read {day(c.checked_at)}
                        {c.seo_score != null && c.geo_score != null ? ` · SEO ${c.seo_score} · GEO ${c.geo_score}` : ""}
                      </div>
                    </div>
                    <div className={`flex-none text-right text-xs font-semibold ${!c.was_read ? "text-amber-800" : n === 0 ? "text-[#00857b]" : "text-[#4a5560]"}`}>
                      {!c.was_read ? "Not read" : n === 0 ? "Clean" : `${n} to fix`}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </aside>

        {reading ? (
          <div className="flex flex-1 items-center justify-center p-8 text-sm text-[#4a5560]">Reading {shortPath(reading)}… this takes a few seconds.</div>
        ) : current ? (
          <PageCheckPane check={current} clientSlug={client.slug} pending={pending} onCheckAgain={() => check(current.url)} />
        ) : (
          <div className="flex flex-1 items-center justify-center p-8 text-center text-sm text-[#4a5560]">
            <p className="max-w-md">
              Type a page address above and press “Check this page now”. You get an SEO and a GEO score for the page, its readings from a live read, what changed since the last crawl, and what is not known yet.
            </p>
          </div>
        )}
      </div>
    </section>
  );
}
