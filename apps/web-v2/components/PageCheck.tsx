"use client";

import Link from "next/link";

import type { PageCheck, PcCheck, PcScore } from "@/lib/site-health";

const shortPath = (url: string) => url.replace(/^https?:\/\/[^/]+/, "") || "/";
const day = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

const STATE: Record<PcCheck["state"], { word: string; cls: string }> = {
  clean: { word: "Clean", cls: "bg-[#e6f7f5] text-[#00665f]" },
  problem: { word: "To fix", cls: "bg-red-50 text-red-700" },
  info: { word: "Note", cls: "bg-[#f1f3f4] text-[#4a5560]" },
  unknown: { word: "Not known", cls: "bg-amber-50 text-amber-800" },
};

function Group({ title, tag, checks }: { title: string; tag: "SEO" | "GEO"; checks: PcCheck[] }) {
  if (checks.length === 0) return null;
  const order = { problem: 0, unknown: 1, info: 2, clean: 3 };
  const sorted = [...checks].sort((a, b) => order[a.state] - order[b.state]);
  return (
    <div className="space-y-2">
      <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">{title}</div>
      {sorted.map((c) => (
        <div key={c.key} className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-[#ececec] bg-white px-[18px] py-3">
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-bold text-[#0a0c0f]">{c.label}</span>
              <span className={`rounded-full px-2 py-0 text-[10px] font-bold ${tag === "SEO" ? "bg-[#e6f7f5] text-[#00665f]" : "bg-[#e9fedc] text-[#2f5a00]"}`}>{tag}</span>
            </div>
            <div className="break-words text-[13px] text-[#4a5560]">{c.detail}</div>
            {c.state === "problem" && c.fix ? (
              <div className="text-[13px] text-[#171a22]">
                <strong>Fix:</strong> {c.fix}
              </div>
            ) : null}
          </div>
          <span className={`flex-none rounded-full px-2.5 py-0.5 text-[11px] font-bold ${STATE[c.state].cls}`}>{STATE[c.state].word}</span>
        </div>
      ))}
    </div>
  );
}

const tone = (score: number) => (score >= 80 ? "#00a99d" : score >= 60 ? "#e08a00" : "#e5484d");
const listed = (names: string[]) => (names.length <= 1 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);

/** A page score on the site audit's weights: the ring, what it stands on, and each signal's points. */
function ScoreCard({ title, question, data }: { title: string; question: string; data: PcScore }) {
  if (data.score == null) return null;
  const colour = tone(data.score);
  const r = 30;
  const around = 2 * Math.PI * r;
  const partial = data.measured_weight < data.total_weight;
  return (
    <div className="min-w-0 flex-1 basis-[340px] rounded-xl border border-[#ececec] bg-white px-[18px] py-4">
      <div className="flex items-center gap-4">
        <svg width="76" height="76" viewBox="0 0 76 76" role="img" aria-label={`${title} ${data.score} out of 100, grade ${data.grade}`} className="flex-none">
          <circle cx="38" cy="38" r={r} fill="none" stroke="#eef0f1" strokeWidth="7" />
          <circle cx="38" cy="38" r={r} fill="none" stroke={colour} strokeWidth="7" strokeLinecap="round" strokeDasharray={`${(around * data.score) / 100} ${around}`} transform="rotate(-90 38 38)" />
          <text x="38" y="38" textAnchor="middle" dominantBaseline="central" className="fill-[#0a0c0f] text-[22px] font-bold">
            {data.score}
          </text>
          <text x="38" y="56" textAnchor="middle" style={{ fill: colour }} className="text-[10px] font-bold">
            {data.grade}
          </text>
        </svg>
        <div className="min-w-0">
          <div className="font-[var(--font-heading)] text-[16px] font-bold text-[#0a0c0f]">{title}</div>
          <div className="text-[13px] text-[#4a5560]">{question}</div>
          <div className="mt-1 text-[12px] text-[#4a5560]">
            {partial
              ? `Scored on ${data.measured_weight} of ${data.total_weight} points. ${listed(data.not_measured)} ${data.not_measured.length === 1 ? "is" : "are"} not measured by a page read.`
              : `Scored on all ${data.total_weight} points, with the site audit's weights.`}
          </div>
        </div>
      </div>
      <table className="mt-3 w-full text-[13px]">
        <thead>
          <tr className="text-left text-[10px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
            <th className="py-1 font-bold">Signal</th>
            <th className="w-[60px] py-1 text-right font-bold">Score</th>
            <th className="w-[76px] py-1 text-right font-bold">Points</th>
          </tr>
        </thead>
        <tbody>
          {data.signals.map((s) => (
            <tr key={s.key} title={s.note || undefined} className="border-t border-[#f1f2f3]">
              <td className={`py-1.5 ${s.score == null ? "text-[#7a838c]" : s.score < 100 ? "font-semibold text-[#0a0c0f]" : "text-[#171a22]"}`}>{s.label}</td>
              <td className="py-1.5 text-right font-semibold tabular-nums" style={s.score == null ? undefined : { color: tone(s.score) }}>
                {s.score == null ? <span className="text-[11px] font-normal text-[#7a838c]">Not measured</span> : s.score}
              </td>
              <td className="py-1.5 text-right tabular-nums text-[#4a5560]">{s.points == null ? "–" : `${s.points} of ${s.weight}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One page read on demand: what was read from it, what changed since the crawl, and what is not known yet. */
export function PageCheckPane({ check, clientSlug, pending, onCheckAgain }: { check: PageCheck; clientSlug: string; pending: boolean; onCheckAgain: () => void }) {
  const crawlDay = check.crawl.date ? day(check.crawl.date) : null;
  const where = !crawlDay ? "The site has not been crawled." : check.crawl.has_page ? `Also in the ${crawlDay} crawl.` : `Not part of the ${crawlDay} crawl.`;
  const toFix = check.counts.seo + check.counts.geo;
  const f = check.facts;
  return (
    <div className="min-w-0 flex-1 overflow-y-auto bg-[#f6f7f7]">
      <div className="border-b border-[#e8e8e8] bg-white px-7 py-4.5">
        <div className="flex flex-wrap items-start justify-between gap-5">
          <div className="min-w-0 flex-1">
            <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">Page check</div>
            <div className="mt-0.5 flex flex-wrap items-baseline gap-2.5">
              <h2 className="break-all font-[var(--font-heading)] text-[20px] font-bold text-[#0a0c0f]">{shortPath(check.url)}</h2>
              <a href={check.url} target="_blank" rel="noreferrer" className="text-xs font-semibold text-[#00a99d] hover:text-[#00756d]">
                Open URL ↗
              </a>
            </div>
            <p className="mt-0.5 text-[13px] text-[#4a5560]">
              Read live on {day(check.checked_at)} by {check.checked_by}. {where} The site scores do not include this read, and the scores here are for this page alone.
            </p>
            {check.read.ok ? (
              <p className="mt-0.5 text-[13px] font-semibold text-[#171a22]">{toFix === 0 ? "Clean" : `${toFix} ${toFix === 1 ? "thing" : "things"} to fix on this page.`}</p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={onCheckAgain}
            disabled={pending}
            className="flex-none cursor-pointer rounded-full bg-[#223540] px-4 py-2 text-[13px] font-semibold text-white transition-opacity hover:opacity-90 disabled:cursor-wait disabled:opacity-60"
          >
            {pending ? "Reading the page…" : "Check again"}
          </button>
        </div>
      </div>

      <div className="space-y-5 px-7 py-4.5 pb-8">
        {!check.read.ok ? (
          <p role="alert" className="rounded-xl border border-amber-200 bg-amber-50 px-[18px] py-3 text-[13px] text-amber-900">
            The page was not read, so there are no readings. {check.read.reason}
          </p>
        ) : null}

        {check.scores?.seo || check.scores?.geo ? (
          <div className="flex flex-wrap items-start gap-4">
            {check.scores.seo ? <ScoreCard title="SEO health" question="Is this page sound for search?" data={check.scores.seo} /> : null}
            {check.scores.geo ? <ScoreCard title="GEO readiness" question="Can AI answers read and cite it?" data={check.scores.geo} /> : null}
          </div>
        ) : check.read.ok && check.scores?.why_not ? (
          <p className="rounded-xl border border-[#ececec] bg-white px-[18px] py-3 text-[13px] text-[#4a5560]">No score. {check.scores.why_not}</p>
        ) : check.read.ok && !check.scores ? (
          <p className="rounded-xl border border-[#ececec] bg-white px-[18px] py-3 text-[13px] text-[#4a5560]">This check was made before pages were scored. Press “Check again” to score it.</p>
        ) : null}

        {check.changes.length > 0 ? (
          <div className="space-y-2">
            <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">Changed since the {crawlDay} crawl</div>
            <div className="rounded-xl border border-[#ececec] bg-white px-[18px] py-3 text-[13px]">
              {check.changes.map((c) => (
                <div key={c.field} className="grid grid-cols-[150px_1fr] gap-3 border-b border-[#f1f2f3] py-1.5 last:border-b-0">
                  <span className="font-semibold text-[#0a0c0f]">{c.field}</span>
                  <span className="break-words text-[#4a5560]">
                    <span className="text-[#7a838c] line-through">{c.was === null || c.was === "" ? "none" : String(c.was)}</span>
                    {" → "}
                    <span className="text-[#171a22]">{c.now === null || c.now === "" ? "none" : String(c.now)}</span>
                  </span>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {check.read.ok && f.title !== undefined ? (
          <div className="rounded-xl border border-[#ececec] bg-white px-[18px] py-3 text-[13px] text-[#4a5560]">
            <div><strong className="text-[#0a0c0f]">Title:</strong> {f.title || "none"}</div>
            <div className="mt-1"><strong className="text-[#0a0c0f]">Meta description:</strong> {f.description || "none"}</div>
            <div className="mt-1"><strong className="text-[#0a0c0f]">Main heading:</strong> {f.h1 || "none"}</div>
            <div className="mt-1">
              {(f.word_count ?? 0).toLocaleString("en-US")} words · {f.headings ?? 0} headings · links to {f.links_out ?? 0} other {f.links_out === 1 ? "page" : "pages"} on the site
            </div>
          </div>
        ) : null}

        <Group title="SEO readings" tag="SEO" checks={check.checks.filter((c) => c.group === "seo")} />
        <Group title="GEO readings" tag="GEO" checks={check.checks.filter((c) => c.group === "geo")} />

        <div className="space-y-2">
          <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">Arrives with time</div>
          {check.waiting.map((w) => (
            <div key={w.key} className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-[#ececec] bg-white px-[18px] py-3">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="font-bold text-[#0a0c0f]">{w.label}</div>
                <div className="text-[13px] text-[#4a5560]">{w.detail}</div>
              </div>
              {w.has_data ? null : <span className="flex-none rounded-full bg-[#f1f3f4] px-2.5 py-0.5 text-[11px] font-bold text-[#4a5560]">No data yet</span>}
            </div>
          ))}
        </div>

        {check.read.ok ? (
          <Link href={`/${clientSlug}/schema?page=${encodeURIComponent(check.normalized_url)}`} className="inline-block text-xs font-semibold text-[#00857b] hover:underline">
            Open this page in Machine Readability →
          </Link>
        ) : null}
      </div>
    </div>
  );
}
