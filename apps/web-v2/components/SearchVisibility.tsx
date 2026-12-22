"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";

import {
  addWatchlistKeywordAction,
  removeWatchlistKeywordAction,
  termDetailAction,
} from "@/app/(app)/[clientSlug]/search-visibility/actions";
import { AllSearch } from "@/components/search-visibility/AllSearch";
import { WatchSuggestions } from "@/components/search-visibility/WatchSuggestions";
import { useVisibilityLog } from "@/components/VisibilityLogPanel";
import type { Client } from "@/lib/api";
import { presets } from "@/lib/bi";
import type { Sv, SvDetail, SvTerm, SvWeek } from "@/lib/search-visibility";

type SvTermWithId = SvTerm & { id?: string };

type ViewMode = "overview" | "terms";
type ChartMetric = "clicks" | "impr" | "pos";
type TermFilter = "all" | "p1" | "mv" | "dis" | "ns";

const shortDate = (iso: string | null | undefined) => {
  if (!iso) return "";
  return new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" });
};

const fullRange = (from: string, to: string) => {
  const f = new Date(`${from}T00:00:00`);
  const t = new Date(`${to}T00:00:00`);
  const fStr = f.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  const tStr = t.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  return `${fStr} – ${tStr}`;
};

const shortPath = (url: string) => url.replace(/^https?:\/\/[^/]+/, "") || "/";

const posGap = (t: SvTerm): number | null => {
  if (t.google.position == null || t.bing.position == null) return null;
  return Math.abs(t.google.position - t.bing.position);
};

const isSourcesDiffer = (t: SvTerm) => {
  const g = posGap(t);
  return (g != null && g >= 5) || Boolean(t.disagree);
};

const bestMove = (t: SvTerm): number | null => {
  if (t.move != null) return t.move;
  return t.bing.move;
};

const isMoved = (t: SvTerm) => {
  const gm = t.move;
  const bm = t.bing.move;
  return (gm != null && Math.abs(gm) >= 0.5) || (bm != null && Math.abs(bm) >= 0.5);
};

function matrixCellStyle(pos: number | null): { bg: string; fg: string; text: string } {
  if (pos == null) return { bg: "#ffffff", fg: "#909a9f", text: "—" };
  const label = `#${pos.toFixed(1).replace(/\.0$/, "")}`;
  if (pos <= 3) return { bg: "#223540", fg: "#ffffff", text: label };
  if (pos <= 10) return { bg: "#c6f2ed", fg: "#00665f", text: label };
  if (pos <= 20) return { bg: "#eef0f1", fg: "#171a22", text: label };
  return { bg: "#f8f8f8", fg: "#4a5560", text: label };
}

function deltaDisplay(
  now: number | null | undefined,
  before: number | null | undefined,
  { lowerIsBetter = false, suffix = "" }: { lowerIsBetter?: boolean; suffix?: string } = {},
): { text: string; color: string } {
  if (now == null || before == null) return { text: "no earlier figure", color: "#7a838c" };
  const diff = +(now - before).toFixed(1);
  if (diff === 0) return { text: "flat", color: "#7a838c" };
  const improved = lowerIsBetter ? diff < 0 : diff > 0;
  const abs = Math.abs(diff).toLocaleString("en-US");
  return {
    text: `${improved ? "▲" : "▼"} ${abs}${suffix} vs before`,
    color: improved ? "#00857b" : "oklch(0.52 0.17 25)",
  };
}

function WeeklyOverviewChart({
  weeks,
  gSeries,
  gSiteSeries,
  bSeries,
  bSiteSeries,
  bingSeriesScope = "watchlist",
  updates,
  annotations,
  metric,
  hasGsc,
  onMetricChange,
}: {
  weeks: string[];
  gSeries: SvWeek[];
  gSiteSeries?: SvWeek[];
  bSeries: SvWeek[];
  bSiteSeries?: SvWeek[];
  bingSeriesScope?: Sv["bing_series_scope"];
  updates: Sv["updates"];
  annotations: Sv["annotations"];
  metric: ChartMetric;
  hasGsc: boolean;
  onMetricChange: (m: ChartMetric) => void;
}) {
  const [selectedUpdateId, setSelectedUpdateId] = useState<string | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  // Drawn at the card's real width, so lines, labels and icons keep their size on a wide screen.
  const wrapRef = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(720);
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const measure = () => setW(Math.max(320, Math.round(el.clientWidth)));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const H = 220;
  const PAD_L = 36;
  const PAD_R = 12;
  const PAD_T = 16;
  const PAD_B = 28;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;

  const site = metric !== "pos";
  const activeGSeries = site && gSiteSeries && gSiteSeries.length > 0 ? gSiteSeries : gSeries;
  const activeBSeries = site && bSiteSeries && bSiteSeries.length > 0 ? bSiteSeries : bSeries;
  const valueOf = (s: SvWeek) => (metric === "clicks" ? s.clicks : metric === "impr" ? s.impressions : s.position);

  const gVals = activeGSeries.map((s) => (site && !hasGsc ? null : valueOf(s)));
  const bVals = activeBSeries.map(valueOf);
  const allNums = [...gVals, ...bVals].filter((v): v is number => v != null);

  const minV = metric === "pos" ? Math.max(1, Math.floor(Math.min(...(allNums.length ? allNums : [1])))) : 0;
  const maxV =
    metric === "pos"
      ? Math.max(minV + 5, Math.ceil(Math.max(...(allNums.length ? allNums : [20]))))
      : Math.max(10, Math.ceil(Math.max(...(allNums.length ? allNums : [10])) * 1.15));

  const xAt = (idx: number) =>
    weeks.length <= 1 ? PAD_L + plotW / 2 : PAD_L + (idx / (weeks.length - 1)) * plotW;

  const yAt = (val: number) => {
    const ratio = (val - minV) / Math.max(0.001, maxV - minV);
    return metric === "pos" ? PAD_T + ratio * plotH : PAD_T + (1 - ratio) * plotH;
  };

  const buildPath = (vals: (number | null)[]) => {
    let d = "";
    vals.forEach((v, i) => {
      if (v == null) return;
      const cmd = d === "" || vals[i - 1] == null ? "M" : "L";
      d += `${cmd}${xAt(i).toFixed(1)} ${yAt(v).toFixed(1)} `;
    });
    return d.trim();
  };

  const gPath = buildPath(gVals);
  const bPath = buildPath(bVals);

  const gridTicks = [0, 0.5, 1].map((t) => {
    const val = minV + t * (maxV - minV);
    const y = yAt(val);
    return {
      y: y.toFixed(1),
      ty: (y + 3).toFixed(1),
      label: metric === "pos" ? `#${Math.round(val)}` : Math.round(val).toLocaleString("en-US"),
    };
  });

  const labelStep = Math.max(1, Math.floor(weeks.length / 4));
  const xLabels = weeks
    .map((w, i) => ({ w, i }))
    .filter(({ i }) => i === 0 || i === weeks.length - 1 || i % labelStep === 0)
    .slice(0, 5);

  const firstTs = weeks.length ? new Date(`${weeks[0]}T00:00:00`).getTime() : 0;
  const lastTs = weeks.length ? new Date(`${weeks[weeks.length - 1]}T00:00:00`).getTime() : 1;
  const spanTs = Math.max(1, lastTs - firstTs);
  const xForDate = (iso: string) => {
    const ts = new Date(`${iso}T00:00:00`).getTime();
    const ratio = Math.max(0, Math.min(1, (ts - firstTs) / spanTs));
    return PAD_L + ratio * plotW;
  };

  const placedIconXs: number[] = [];
  const updateBands = updates
    .map((u) => {
      if (!weeks.length) return null;
      const x1 = xForDate(u.begin);
      const x2 = u.end ? xForDate(u.end) : x1 + 14;
      const w = Math.max(10, x2 - x1);
      let ix = Math.min(W - PAD_R - 11, Math.max(PAD_L + 11, x1 + w / 2));
      while (placedIconXs.some((px) => Math.abs(px - ix) < 22)) {
        if (ix + 22 <= W - PAD_R - 11) {
          ix += 22;
        } else {
          ix -= 22;
          break;
        }
      }
      placedIconXs.push(ix);
      return {
        id: u.id,
        title: u.title,
        begin: u.begin,
        end: u.end,
        summary: u.summary,
        url: u.url,
        x: x1,
        w,
        ix,
      };
    })
    .filter(
      (
        b,
      ): b is {
        id: string;
        title: string;
        begin: string;
        end: string | null;
        summary: string | null;
        url: string | null;
        x: number;
        w: number;
        ix: number;
      } => b !== null,
    );

  const selectedUpdate = updateBands.find((b) => b.id === selectedUpdateId) ?? null;

  const visMarkers = annotations
    .filter((a) => weeks.length > 0 && a.date >= weeks[0])
    .map((a) => ({ id: a.id, x: xForDate(a.date), label: a.description }));

  const clampedHoverIdx = hoverIdx != null && hoverIdx >= 0 && hoverIdx < weeks.length ? hoverIdx : null;
  const hoverWeek = clampedHoverIdx != null ? weeks[clampedHoverIdx] : null;
  const hoverG = clampedHoverIdx != null ? gVals[clampedHoverIdx] : null;
  const hoverB = clampedHoverIdx != null ? bVals[clampedHoverIdx] : null;
  const hoverX = clampedHoverIdx != null ? xAt(clampedHoverIdx) : null;

  const formatHoverVal = (val: number | null | undefined) => {
    if (val == null) return "—";
    if (metric === "pos") return `#${val.toFixed(1).replace(/\.0$/, "")}`;
    return Math.round(val).toLocaleString("en-US");
  };

  return (
    <div className="flex flex-col gap-2.5 rounded-xl border border-[#ececec] bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">
          {metric === "clicks" ? "Weekly clicks" : metric === "impr" ? "Weekly impressions" : "Weekly average position"}
        </div>
        <div className="flex gap-0.5 rounded-full bg-[#f1f3f4] p-[3px]">
          {(
            [
              { id: "clicks", label: "Clicks" },
              { id: "impr", label: "Impressions" },
              { id: "pos", label: "Watchlist position" },
            ] as const
          ).map((m) => (
            <button
              key={m.id}
              type="button"
              onClick={() => onMetricChange(m.id)}
              className={`cursor-pointer whitespace-nowrap rounded-full px-3 py-1 text-[11px] font-semibold transition-colors ${
                metric === m.id ? "bg-[#223540] text-white" : "text-[#4a5560] hover:text-[#0a0c0f]"
              }`}
            >
              {m.label}
            </button>
          ))}
        </div>
      </div>

      <div ref={wrapRef} className="relative">
        <svg
          width="100%"
          height={H}
          viewBox={`0 0 ${W} ${H}`}
          className="block overflow-visible"
          onMouseLeave={() => setHoverIdx(null)}
          onMouseMove={(e) => {
            if (weeks.length === 0) return;
            if (weeks.length === 1) {
              setHoverIdx(0);
              return;
            }
            const rect = e.currentTarget.getBoundingClientRect();
            const svgX = ((e.clientX - rect.left) / rect.width) * W;
            const idx = Math.round(((svgX - PAD_L) / plotW) * (weeks.length - 1));
            setHoverIdx(Math.max(0, Math.min(weeks.length - 1, idx)));
          }}
        >
        {updateBands.map((b) => {
          const isSelected = selectedUpdateId === b.id;
          return (
            <rect
              key={b.id}
              x={b.x}
              y={PAD_T - 4}
              width={b.w}
              height={plotH + 8}
              fill={isSelected ? "oklch(0.91 0.05 60)" : "oklch(0.95 0.03 60)"}
              className="cursor-pointer transition-colors"
              onClick={() => setSelectedUpdateId(isSelected ? null : b.id)}
            >
              <title>{b.title}</title>
            </rect>
          );
        })}

        {visMarkers.map((m) => (
          <g key={m.id}>
            <line
              x1={m.x}
              x2={m.x}
              y1={PAD_T}
              y2={PAD_T + plotH}
              stroke="#00a99d"
              strokeWidth="1.2"
              strokeDasharray="3 3"
            />
            <circle cx={m.x} cy={PAD_T + 4} r="3.5" fill="#00a99d" />
            <title>{m.label}</title>
          </g>
        ))}

        {gridTicks.map((g, idx) => (
          <g key={idx}>
            <line x1={PAD_L} x2={W - PAD_R} y1={g.y} y2={g.y} stroke="#eef0f1" />
            <text x={PAD_L - 8} y={g.ty} fontSize="11" textAnchor="end" fill="#909a9f">
              {g.label}
            </text>
          </g>
        ))}

        {bPath ? <path d={bPath} fill="none" stroke="#223540" strokeWidth="1.75" strokeDasharray="5 4" /> : null}
        {gPath ? <path d={gPath} fill="none" stroke="#00a99d" strokeWidth="2" strokeLinejoin="round" /> : null}

        {updateBands.map((b) => {
          const isSelected = selectedUpdateId === b.id;
          const cy = PAD_T + 2;
          return (
            <g
              key={`icon-${b.id}`}
              role="button"
              tabIndex={0}
              aria-label={`View Google update: ${b.title}`}
              aria-pressed={isSelected}
              className="cursor-pointer focus:outline-none"
              onClick={() => setSelectedUpdateId(isSelected ? null : b.id)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  setSelectedUpdateId(isSelected ? null : b.id);
                }
              }}
            >
              <title>{`${b.title} (${shortDate(b.begin)}${b.end ? ` – ${shortDate(b.end)}` : ", rolling out"})`}</title>
              <circle
                cx={b.ix}
                cy={cy}
                r="9.5"
                fill="#ffffff"
                stroke={isSelected ? "#d97706" : "#d8dde2"}
                strokeWidth={isSelected ? "1.6" : "1"}
              />
              <g transform={`translate(${b.ix - 6}, ${cy - 6}) scale(0.5)`}>
                <path
                  d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z"
                  fill="#4285F4"
                />
                <path
                  d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"
                  fill="#34A853"
                />
                <path
                  d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"
                  fill="#FBBC05"
                />
                <path
                  d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"
                  fill="#EA4335"
                />
              </g>
            </g>
          );
        })}

        {xLabels.map(({ w, i }) => (
          <text key={w} x={xAt(i)} y={H - 8} fontSize="11" textAnchor="middle" fill="#909a9f">
            {shortDate(w)}
          </text>
        ))}

        {hoverX != null ? (
          <g className="pointer-events-none">
            <line
              x1={hoverX}
              x2={hoverX}
              y1={PAD_T}
              y2={PAD_T + plotH}
              stroke="#cbd2d9"
              strokeWidth="1"
              strokeDasharray="3 3"
            />
            {hoverB != null ? (
              <circle
                cx={hoverX}
                cy={yAt(hoverB)}
                r="4"
                fill="#223540"
                stroke="#ffffff"
                strokeWidth="1.5"
              />
            ) : null}
            {hoverG != null ? (
              <circle
                cx={hoverX}
                cy={yAt(hoverG)}
                r="4.5"
                fill="#00a99d"
                stroke="#ffffff"
                strokeWidth="1.5"
              />
            ) : null}
          </g>
        ) : null}
        </svg>

        {hoverWeek != null && hoverX != null ? (
          <div
            className="pointer-events-none absolute top-7 z-10 min-w-[140px] rounded-lg border border-[#e2e6ea] bg-white/95 px-2.5 py-2 text-xs shadow-md backdrop-blur-xs"
            style={{
              left: `${(hoverX / W) * 100}%`,
              transform: hoverX / W > 0.65 ? "translateX(calc(-100% - 10px))" : "translateX(10px)",
            }}
          >
            <div className="mb-1 font-semibold text-[#0a0c0f]">Week of {shortDate(hoverWeek)}</div>
            <div className="flex items-center justify-between gap-4 text-[#171a22]">
              <span className="inline-flex items-center gap-1.5 text-[#4a5560]">
                <span className="h-2 w-2 rounded-full bg-[#00a99d]" />
                Google
              </span>
              <span className="font-semibold tabular-nums">{formatHoverVal(hoverG)}</span>
            </div>
            <div className="mt-0.5 flex items-center justify-between gap-4 text-[#171a22]">
              <span className="inline-flex items-center gap-1.5 text-[#4a5560]">
                <span className="h-2 w-2 rounded-full bg-[#223540]" />
                Bing
              </span>
              <span className="font-semibold tabular-nums">{formatHoverVal(hoverB)}</span>
            </div>
          </div>
        ) : null}
      </div>

      {selectedUpdate ? (
        <div className="flex items-start justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-[#171a22]">
          <div className="space-y-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-[#0a0c0f]">{selectedUpdate.title}</span>
              <span className="text-[11px] text-[#4a5560]">
                {shortDate(selectedUpdate.begin)}
                {selectedUpdate.end ? ` – ${shortDate(selectedUpdate.end)}` : " – rolling out"}
              </span>
            </div>
            {selectedUpdate.summary ? <p className="text-[#4a5560]">{selectedUpdate.summary}</p> : null}
            {selectedUpdate.url ? (
              <a
                href={selectedUpdate.url}
                target="_blank"
                rel="noreferrer"
                className="inline-block font-semibold text-[#00857b] hover:underline"
              >
                Google Search Status details →
              </a>
            ) : null}
          </div>
          <button
            type="button"
            onClick={() => setSelectedUpdateId(null)}
            aria-label="Close update details"
            className="shrink-0 rounded px-1.5 py-0.5 text-[#4a5560] hover:bg-amber-100 hover:text-[#0a0c0f]"
          >
            ×
          </button>
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-4 text-[11px] text-[#4a5560]">
        <span className="inline-flex items-center gap-1.5">
          <span className="h-[2.5px] w-3.5 bg-[#00a99d]" /> Google
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="w-3.5 border-t-2 border-dashed border-[#223540]" />{" "}
          {metric === "pos" && bingSeriesScope === "site" ? "Bing (site-wide)" : "Bing"}
        </span>
        <span className="text-[#7a838c]">
          · {metric === "clicks" ? "All search clicks" : metric === "impr" ? "All search impressions" : "Watchlist average position"}
        </span>
        {updateBands.length > 0 ? (
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-sm bg-[oklch(0.95_0.03_60)]" /> Google update (click icon for details)
          </span>
        ) : null}
        {visMarkers.length > 0 ? (
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-[#00a99d]" /> Visibility check logged
          </span>
        ) : null}
        {metric === "pos" ? <span className="text-[#7a838c]">Higher on the chart is better.</span> : null}
      </div>
    </div>
  );
}

function TermWeeklyChart({ weeks, trend }: { weeks: string[]; trend: (number | null)[] }) {
  const W = 640;
  const H = 150;
  const PAD_L = 30;
  const PAD_R = 10;
  const PAD_T = 12;
  const PAD_B = 22;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;

  const valid = trend.filter((v): v is number => v != null);
  if (valid.length === 0) {
    return (
      <div className="rounded-xl border border-[#ececec] bg-white p-4">
        <div className="font-[var(--font-heading)] text-[15px] font-bold text-[#0a0c0f]">
          Google position by week
        </div>
        <p className="mt-2 text-xs text-[#7a838c]">
          Not enough Search Console impressions in this range to draw a weekly trend.
        </p>
      </div>
    );
  }

  const minV = Math.max(1, Math.floor(Math.min(...valid)));
  const maxV = Math.max(minV + 4, Math.ceil(Math.max(...valid)));
  const xAt = (i: number) =>
    trend.length <= 1 ? PAD_L + plotW / 2 : PAD_L + (i / (trend.length - 1)) * plotW;
  const yAt = (v: number) => PAD_T + ((v - minV) / Math.max(0.001, maxV - minV)) * plotH;

  let path = "";
  trend.forEach((v, i) => {
    if (v == null) return;
    const cmd = path === "" || trend[i - 1] == null ? "M" : "L";
    path += `${cmd}${xAt(i).toFixed(1)} ${yAt(v).toFixed(1)} `;
  });

  const ticks = [minV, Math.round((minV + maxV) / 2), maxV];

  return (
    <div className="flex flex-col gap-2.5 rounded-xl border border-[#ececec] bg-white p-4">
      <div className="font-[var(--font-heading)] text-[15px] font-bold text-[#0a0c0f]">
        Google position by week
      </div>
      <svg width="100%" viewBox={`0 0 ${W} ${H}`} className="block">
        {ticks.map((t, idx) => {
          const y = yAt(t);
          return (
            <g key={idx}>
              <line x1={PAD_L} x2={W - PAD_R} y1={y} y2={y} stroke="#eef0f1" />
              <text x={PAD_L - 6} y={y + 3} fontSize="10" textAnchor="end" fill="#909a9f">
                #{t}
              </text>
            </g>
          );
        })}
        {path ? <path d={path.trim()} fill="none" stroke="#00a99d" strokeWidth="2.5" strokeLinejoin="round" /> : null}
        {weeks.length > 1 ? (
          <>
            <text x={PAD_L} y={H - 4} fontSize="10" fill="#909a9f">
              {shortDate(weeks[0])}
            </text>
            <text x={W - PAD_R} y={H - 4} fontSize="10" textAnchor="end" fill="#909a9f">
              {shortDate(weeks[weeks.length - 1])}
            </text>
          </>
        ) : null}
      </svg>
      <div className="text-[11px] text-[#7a838c]">
        Higher on the chart is better. Weeks with fewer than 10 impressions aren&apos;t drawn.
      </div>
    </div>
  );
}

export function SearchVisibility({
  client,
  from,
  to,
  bucket,
  data,
  error,
}: {
  client: Client;
  from: string;
  to: string;
  bucket: string;
  data: Sv | null;
  error: string | null;
}) {
  const router = useRouter();
  const [view, setView] = useState<ViewMode>("overview");
  const [metric, setMetric] = useState<ChartMetric>("clicks");
  const [filter, setFilter] = useState<TermFilter>("all");
  const [topicFilter, setTopicFilter] = useState<string>(bucket || "");
  const [query, setQuery] = useState("");
  const [matrixShowAll, setMatrixShowAll] = useState(false);
  const [selectedTermKey, setSelectedTermKey] = useState<string>(data?.terms[0]?.key ?? "");
  const [removedKeys, setRemovedKeys] = useState<Record<string, boolean>>({});
  const [removingKey, setRemovingKey] = useState<string | null>(null);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const visibilityLog = useVisibilityLog();
  const checkLogged = visibilityLog.saves > 0;
  const [detail, setDetail] = useState<SvDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [customOpen, setCustomOpen] = useState(false);
  const [customFrom, setCustomFrom] = useState(from);
  const [customTo, setCustomTo] = useState(to);

  const periodPresets = useMemo(() => presets(), []);
  const activePreset = periodPresets.find((p) => p.from === from && p.to === to)?.key ?? "custom";

  const hasGsc = Boolean(data?.sources.google_through);

  const activeTerms = useMemo(
    () => (data?.terms ?? []).filter((t) => !removedKeys[t.key]),
    [data?.terms, removedKeys],
  );

  const topicFilteredTerms = useMemo(
    () => (topicFilter ? activeTerms.filter((t) => t.bucket_id === topicFilter || t.bucket === topicFilter) : activeTerms),
    [activeTerms, topicFilter],
  );

  const filteredTerms = useMemo(() => {
    const q = query.trim().toLowerCase();
    return topicFilteredTerms
      .filter((t) => {
        if (q && !t.term.toLowerCase().includes(q) && !t.bucket.toLowerCase().includes(q)) return false;
        if (filter === "p1") return t.google.position != null && t.google.position <= 10;
        if (filter === "mv") return isMoved(t);
        if (filter === "dis") return isSourcesDiffer(t);
        if (filter === "ns") return t.google.position == null && t.bing.position == null && t.ser.position == null;
        return true;
      })
      .sort((a, b) => (b.volume ?? -1) - (a.volume ?? -1));
  }, [topicFilteredTerms, query, filter]);

  const filterCounts = useMemo(
    () => ({
      all: topicFilteredTerms.length,
      p1: topicFilteredTerms.filter((t) => t.google.position != null && t.google.position <= 10).length,
      mv: topicFilteredTerms.filter(isMoved).length,
      dis: topicFilteredTerms.filter(isSourcesDiffer).length,
      ns: topicFilteredTerms.filter((t) => t.google.position == null && t.bing.position == null && t.ser.position == null).length,
    }),
    [topicFilteredTerms],
  );

  const selectedTerm =
    filteredTerms.find((t) => t.key === selectedTermKey) ?? filteredTerms[0] ?? activeTerms[0] ?? null;

  useEffect(() => {
    if (view !== "terms" || !selectedTerm) return;
    let alive = true;
    setDetailLoading(true);
    termDetailAction(client.id, selectedTerm.term, from, to).then((res) => {
      if (!alive) return;
      setDetail(res.ok ? res.detail : null);
      setDetailLoading(false);
    });
    return () => {
      alive = false;
    };
  }, [view, selectedTerm?.term, client.id, from, to]);

  const navigateRange = (nextFrom: string, nextTo: string, nextBucket = topicFilter) => {
    const qs = new URLSearchParams({ from: nextFrom, to: nextTo });
    if (nextBucket) qs.set("bucket", nextBucket);
    router.push(`/${client.slug}/search-visibility?${qs.toString()}`);
  };

  /** Put a search on the watchlist, in the topic picked below or the first one. */
  const watchTerm = async (queryText: string): Promise<boolean> => {
    const bucketId = data?.buckets.find((b) => b.id === topicFilter)?.id ?? data?.buckets[0]?.id ?? null;
    const res = await addWatchlistKeywordAction(
      client.id,
      { keyword: queryText, bucket_id: bucketId, bucket_name: bucketId ? null : "General" },
      client.slug,
    );
    if (res.ok) router.refresh();
    return res.ok;
  };

  const handleRemoveTerm = async (term: SvTermWithId) => {
    setRemoveError(null);
    if (!term.id) {
      setRemovedKeys((prev) => ({ ...prev, [term.key]: true }));
      return;
    }
    setRemovingKey(term.key);
    setRemovedKeys((prev) => ({ ...prev, [term.key]: true }));
    const res = await removeWatchlistKeywordAction(client.id, term.id, client.slug);
    setRemovingKey(null);
    if (!res.ok) {
      setRemovedKeys((prev) => {
        const next = { ...prev };
        delete next[term.key];
        return next;
      });
      setRemoveError(res.error);
      return;
    }
    router.refresh();
  };

  const openTerm = (termKey: string) => {
    setRemoveError(null);
    setSelectedTermKey(termKey);
    setView("terms");
  };

  if (error) {
    return (
      <section className="max-w-4xl space-y-4">
        <h1 className="font-[var(--font-heading)] text-2xl font-bold">Search visibility</h1>
        <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">
          {error}
        </p>
      </section>
    );
  }

  if (!data) return null;

  // The watchlist part of the overview follows the topic picked; the all-search part never does.
  const overviewTerms = topicFilteredTerms;
  const serverScoped = topicFilter === (bucket || "");
  const none = { text: "", color: "#7a838c" };
  const showingDelta = hasGsc && serverScoped ? deltaDisplay(data.now.showing, data.before.showing) : none;
  const p1Delta = hasGsc && serverScoped ? deltaDisplay(data.now.page_one, data.before.page_one) : none;
  const posDelta = hasGsc && serverScoped ? deltaDisplay(data.now.position, data.before.position, { lowerIsBetter: true }) : none;

  const wShowing = overviewTerms.filter((t) => t.google.impressions > 0).length;
  const wP1 = overviewTerms.filter((t) => t.google.position != null && t.google.position <= 10).length;
  const wPlaced = overviewTerms.filter((t) => t.google.position != null && t.google.impressions > 0);
  const wPlacedImpressions = wPlaced.reduce((a, t) => a + t.google.impressions, 0);
  const wAvg = wPlacedImpressions
    ? wPlaced.reduce((a, t) => a + (t.google.position ?? 0) * t.google.impressions, 0) / wPlacedImpressions
    : null;
  const wClicksGoogle = overviewTerms.reduce((a, t) => a + t.google.clicks, 0);
  const wClicksBing = overviewTerms.reduce((a, t) => a + t.bing.clicks, 0);

  const bandOf = (pos: number | null) =>
    pos == null ? "none" : pos <= 3 ? "top3" : pos <= 10 ? "top10" : pos <= 20 ? "top20" : "beyond";
  const distTotal = Math.max(1, overviewTerms.length);
  const distRows = [
    { key: "top3", label: "Top 3", color: "#223540" },
    { key: "top10", label: "4–10", color: "#00a99d" },
    { key: "top20", label: "11–20", color: "#909a9f" },
    { key: "beyond", label: "21+", color: "#c5cdd2" },
    { key: "none", label: "Not showing", color: "#e3e6e8" },
  ].map((d) => {
    const n = overviewTerms.filter((t) => bandOf(t.google.position) === d.key).length;
    const prev = overviewTerms.filter((t) => bandOf(t.google.position_before) === d.key).length;
    return {
      ...d,
      n,
      p: prev,
      w: `${Math.round((n / distTotal) * 100)}%`,
      pw: `${Math.round((prev / distTotal) * 100)}%`,
    };
  });

  const serShowing = overviewTerms.filter((t) => t.ser.position != null).length;
  const serP1 = overviewTerms.filter((t) => t.ser.position != null && t.ser.position <= 10).length;

  const matrixTerms = [...overviewTerms].sort((a, b) => (b.volume ?? -1) - (a.volume ?? -1));
  const shownMatrix = matrixShowAll ? matrixTerms : matrixTerms.slice(0, 8);

  const topicStats = data.buckets
    .map((b) => {
      const list = activeTerms.filter((t) => t.bucket_id === b.id);
      const p1 = list.filter((t) => t.google.position != null && t.google.position <= 10).length;
      // Impression-weighted, like the headline average position: a term seen 10 times can't count as much as one seen 1,000.
      const placed = list.filter((t) => t.google.position != null && t.google.impressions > 0);
      const placedImpressions = placed.reduce((a, t) => a + t.google.impressions, 0);
      const avg = placedImpressions
        ? (placed.reduce((a, t) => a + (t.google.position ?? 0) * t.google.impressions, 0) / placedImpressions).toFixed(1)
        : "—";
      const share = list.length ? (p1 / list.length) * 100 : 0;
      return { id: b.id, name: b.name, n: list.length, p1, avg, share };
    })
    .filter((t) => t.n > 0)
    .sort((a, b) => b.share - a.share);

  const mergedMoves = overviewTerms
    .flatMap((t) => {
      const out: {
        key: string;
        term: string;
        src: "Google" | "Bing";
        from: number;
        to: number;
        delta: number;
      }[] = [];
      if (t.move != null && Math.abs(t.move) >= 0.5 && t.google.position != null && t.google.position_before != null) {
        out.push({
          key: t.key,
          term: t.term,
          src: "Google",
          from: +t.google.position_before.toFixed(1),
          to: +t.google.position.toFixed(1),
          delta: +t.move.toFixed(1),
        });
      }
      if (t.bing.move != null && Math.abs(t.bing.move) >= 0.5 && t.bing.position != null && t.bing.position_before != null) {
        out.push({
          key: t.key,
          term: t.term,
          src: "Bing",
          from: +t.bing.position_before.toFixed(1),
          to: +t.bing.position.toFixed(1),
          delta: +t.bing.move.toFixed(1),
        });
      }
      return out;
    })
    .sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta))
    .slice(0, 8);

  const activeTopicName = data.buckets.find((b) => b.id === topicFilter || b.name === topicFilter)?.name ?? topicFilter;

  return (
    <section className="-m-8 flex min-h-[calc(100vh-3.5rem)] flex-col bg-[#f6f7f7] lg:h-[calc(100vh-3.5rem)] lg:overflow-hidden">
      {/* Header */}
      <header className="flex flex-none flex-col gap-3 border-b border-[#e8e8e8] bg-white px-6 py-4 pb-3.5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="font-[var(--font-heading)] text-2xl font-bold text-[#0a0c0f]">Search visibility</h1>
              <div role="tablist" aria-label="Search visibility view" className="ml-1 flex gap-0.5 rounded-full bg-[#f1f3f4] p-[3px]">
                {(
                  [
                    { id: "overview", label: "Overview" },
                    { id: "terms", label: "Terms" },
                  ] as const
                ).map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    role="tab"
                    aria-selected={view === t.id}
                    onClick={() => setView(t.id)}
                    className={`cursor-pointer whitespace-nowrap rounded-full px-4 py-1 text-xs font-semibold transition-colors ${
                      view === t.id ? "bg-[#223540] text-white" : "text-[#4a5560] hover:text-[#0a0c0f]"
                    }`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </div>
            <p className="mt-0.5 text-[13px] text-[#4a5560]">
              Everything the site shows for in Google and Bing, then how your {data.terms_total} watched terms sit inside it.
            </p>
          </div>

          <button
            type="button"
            onClick={() => visibilityLog.openLog({ defaultSummary: `Visibility check (${fullRange(from, to)})` })}
            className={`flex-none cursor-pointer rounded-full border px-3.5 py-2 text-xs font-semibold transition-colors ${
              checkLogged
                ? "border-[#c6f2ed] bg-[#e6f7f5] text-[#00665f]"
                : "border-[#d3d7d9] bg-white text-[#223540] hover:border-[#e6f7f5] hover:bg-[#e6f7f5]"
            }`}
          >
            {checkLogged ? "Visibility check logged ✓" : "Log visibility check"}
          </button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex gap-0.5 rounded-full border border-[#e3e6e8] p-0.5">
              {(
                [
                  { key: "28", label: "Last 28 days" },
                  { key: "90", label: "Last 3 months" },
                  { key: "365", label: "Last 12 months" },
                ] as const
              ).map((p) => {
                const match = periodPresets.find((x) => x.key === p.key);
                const isActive = activePreset === p.key && !customOpen;
                return (
                  <button
                    key={p.key}
                    type="button"
                    onClick={() => {
                      setCustomOpen(false);
                      if (match) navigateRange(match.from, match.to);
                    }}
                    className={`cursor-pointer whitespace-nowrap rounded-full px-3 py-1 text-xs font-semibold transition-colors ${
                      isActive ? "bg-[#223540] text-white" : "text-[#4a5560] hover:text-[#0a0c0f]"
                    }`}
                  >
                    {p.label}
                  </button>
                );
              })}
              <button
                type="button"
                onClick={() => setCustomOpen((v) => !v)}
                className={`cursor-pointer whitespace-nowrap rounded-full px-3 py-1 text-xs font-semibold transition-colors ${
                  activePreset === "custom" || customOpen ? "bg-[#223540] text-white" : "text-[#4a5560] hover:text-[#0a0c0f]"
                }`}
              >
                Custom
              </button>
            </div>

            {customOpen ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  setCustomOpen(false);
                  navigateRange(customFrom, customTo);
                }}
                className="flex items-center gap-1.5"
              >
                <input
                  type="date"
                  value={customFrom}
                  onChange={(e) => setCustomFrom(e.target.value)}
                  className="rounded-lg border border-[#e3e6e8] px-2 py-1 text-xs"
                />
                <span className="text-xs text-[#7a838c]">to</span>
                <input
                  type="date"
                  value={customTo}
                  onChange={(e) => setCustomTo(e.target.value)}
                  className="rounded-lg border border-[#e3e6e8] px-2 py-1 text-xs"
                />
                <button
                  type="submit"
                  className="cursor-pointer rounded-full bg-[#223540] px-3 py-1 text-xs font-semibold text-white"
                >
                  Apply
                </button>
              </form>
            ) : null}

            {view === "terms" ? (
              <select
                aria-label="Filter by topic"
                value={topicFilter}
                onChange={(e) => setTopicFilter(e.target.value)}
                className="rounded-full border border-[#e3e6e8] bg-white px-3 py-1 text-xs font-semibold text-[#223540]"
              >
                <option value="">All topics</option>
                {data.buckets.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </select>
            ) : null}

            <span className="text-xs text-[#7a838c]">{fullRange(from, to)} vs. the period before</span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <span
              title={hasGsc ? `Google Search Console data through ${data.sources.google_through}` : "Search Console is not connected"}
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                hasGsc
                  ? "bg-[#e6f7f5] text-[#00665f]"
                  : "bg-[oklch(0.965_0.025_25)] text-[oklch(0.48_0.17_25)]"
              }`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${hasGsc ? "bg-[#00a99d]" : "bg-[oklch(0.48_0.17_25)]"}`} />
              Search Console · {hasGsc ? shortDate(data.sources.google_through) : "not connected"}
            </span>

            <span
              title={data.sources.has_bing ? `Bing Webmaster weekly data through ${data.sources.bing_through}` : "No Bing Webmaster data"}
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                data.sources.has_bing
                  ? "bg-[oklch(0.97_0.045_85)] text-[oklch(0.42_0.1_65)]"
                  : "bg-[#f1f3f4] text-[#7a838c]"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  data.sources.has_bing ? "bg-[oklch(0.68_0.16_65)]" : "bg-[#909a9f]"
                }`}
              />
              Bing · {data.sources.has_bing ? shortDate(data.sources.bing_through) : "no data"}
            </span>

            <span
              title={data.sources.ser_to ? `SE Ranking tracked ${data.sources.ser_tracked} terms through ${data.sources.ser_to}` : "No SE Ranking data"}
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                data.sources.ser_to ? "bg-[#e6f7f5] text-[#00665f]" : "bg-[#f1f3f4] text-[#7a838c]"
              }`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${data.sources.ser_to ? "bg-[#00a99d]" : "bg-[#909a9f]"}`} />
              SE Ranking · {data.sources.ser_to ? shortDate(data.sources.ser_to) : "not tracked"}
            </span>
          </div>
        </div>
      </header>

      {/* Search Console Not Connected Banner */}
      {!hasGsc ? (
        <div className="mx-6 mt-4 flex flex-none flex-wrap items-center justify-between gap-4 rounded-xl border border-dashed border-[oklch(0.82_0.08_25)] bg-white px-4 py-3">
          <div>
            <div className="font-bold text-[oklch(0.48_0.17_25)]">Search Console isn&apos;t connected</div>
            <div className="text-[13px] text-[#4a5560]">
              Google numbers below stay empty until it is. Bing and SE Ranking still report.
            </div>
          </div>
          <Link
            href={`/${client.slug}/settings/connections`}
            className="flex-none rounded-full bg-[#223540] px-4 py-2 text-[13px] font-semibold text-white hover:opacity-90"
          >
            Connect Search Console
          </Link>
        </div>
      ) : null}

      {view === "overview" ? (
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4 pb-8">
          <div className="space-y-8">
            <AllSearch
              client={client}
              from={from}
              to={to}
              data={data}
              hasGsc={hasGsc}
              onAdd={watchTerm}
              chart={
                <WeeklyOverviewChart
                  weeks={data.weeks}
                  gSeries={data.series}
                  gSiteSeries={data.google_site_series}
                  bSeries={data.bing_series}
                  bSiteSeries={data.bing_site_series}
                  bingSeriesScope={data.bing_series_scope}
                  updates={data.updates}
                  annotations={data.annotations}
                  metric={metric}
                  hasGsc={hasGsc}
                  onMetricChange={setMetric}
                />
              }
            />

            <WatchSuggestions
              client={client}
              hasData={hasGsc || data.sources.has_bing}
              onChanged={() => router.refresh()}
            />

            <div className="space-y-4">
              <div className="flex flex-wrap items-end justify-between gap-3">
                <div>
                  <h2 className="font-[var(--font-heading)] text-lg font-bold text-[#0a0c0f]">Watchlist</h2>
                  <p className="text-[13px] text-[#4a5560]">
                    Where your {overviewTerms.length} watched term{overviewTerms.length === 1 ? "" : "s"}
                    {topicFilter ? ` in ${activeTopicName}` : ""} rank, and what moved since the period before.
                  </p>
                </div>
                <select
                  aria-label="Filter by topic"
                  value={topicFilter}
                  onChange={(e) => setTopicFilter(e.target.value)}
                  className="rounded-full border border-[#e3e6e8] bg-white px-3 py-1 text-xs font-semibold text-[#223540]"
                >
                  <option value="">All topics</option>
                  {data.buckets.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
              </div>

              <div className="grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-[#ececec] bg-[#ececec] lg:grid-cols-5">
                {[
                  {
                    label: "Showing in Google",
                    value: hasGsc ? `${wShowing} of ${overviewTerms.length}` : "—",
                    delta: showingDelta,
                  },
                  { label: "On page one", value: hasGsc ? String(wP1) : "—", delta: p1Delta },
                  {
                    label: "Average position · Search Console",
                    // The server's figure when the screen shows its scope, so the value and its change share one basis.
                    value: hasGsc
                      ? serverScoped && data.now.position != null
                        ? `#${data.now.position.toFixed(1)}`
                        : wAvg != null
                          ? `#${wAvg.toFixed(1)}`
                          : "—"
                      : "—",
                    delta: posDelta,
                  },
                  {
                    // Never added together: Search Console clicks are the figure, Bing's are shown beside them on their own.
                    label: "Search Console clicks",
                    value: hasGsc ? wClicksGoogle.toLocaleString("en-US") : "—",
                    delta: {
                      text: data.sources.has_bing ? `Bing ${wClicksBing.toLocaleString("en-US")} clicks` : "Bing not connected",
                      color: "#7a838c",
                    },
                  },
                  {
                    label: "SE Ranking",
                    value: data.sources.ser_to ? `${serShowing} ranking` : "—",
                    delta: {
                      text: data.sources.ser_to ? `${serP1} on page one · checked ${shortDate(data.sources.ser_to)}` : "not tracked",
                      color: "#7a838c",
                    },
                  },
                ].map((c) => (
                  <div key={c.label} className="flex flex-col gap-1 bg-white px-4 py-3">
                    <div className="text-[10px] font-bold uppercase tracking-[0.1em] text-[#7a838c]">{c.label}</div>
                    <div className="font-[var(--font-heading)] text-[20px] font-bold leading-none text-[#0a0c0f] tabular-nums">{c.value}</div>
                    <div className="min-h-[16px] text-xs font-semibold" style={{ color: c.delta.color }}>
                      {c.delta.text}
                    </div>
                  </div>
                ))}
              </div>

              <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[1.5fr_1fr]">
                <div className="flex flex-col gap-2.5 rounded-xl border border-[#ececec] bg-white p-4">
                  <div className="flex items-baseline justify-between gap-3">
                    <div>
                      <div className="font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">
                        Rank check, term by engine
                      </div>
                      <div className="text-xs text-[#7a838c]">Darker means a better position. Click a term to open it.</div>
                    </div>
                    {matrixTerms.length > 8 ? (
                      <button
                        type="button"
                        onClick={() => setMatrixShowAll((v) => !v)}
                        className="flex-none cursor-pointer text-xs font-semibold text-[#00857b] hover:underline"
                      >
                        {matrixShowAll ? "Show top 8" : `Show all ${matrixTerms.length}`}
                      </button>
                    ) : null}
                  </div>

                  <div className="flex flex-wrap gap-3 text-[11px] text-[#4a5560]">
                    {[
                      { t: "Top 3", bg: "#223540", border: "#223540" },
                      { t: "4–10", bg: "#c6f2ed", border: "#c6f2ed" },
                      { t: "11–20", bg: "#eef0f1", border: "#eef0f1" },
                      { t: "21+", bg: "#f8f8f8", border: "#e3e6e8" },
                    ].map((l) => (
                      <span key={l.t} className="inline-flex items-center gap-1.5">
                        <span className="h-2.5 w-2.5 rounded-[2px] border" style={{ background: l.bg, borderColor: l.border }} />
                        {l.t}
                      </span>
                    ))}
                  </div>

                  <div className="overflow-hidden rounded-[10px] border border-[#ececec]">
                    <div className="grid grid-cols-[minmax(0,1fr)_84px_84px_84px] border-b border-[#ececec] bg-[#fbfbfb] text-[11px] font-semibold text-[#4a5560]">
                      <span className="px-3 py-2">Term</span>
                      <span className="py-2 text-center">Google</span>
                      <span className="py-2 text-center">Bing</span>
                      <span className="py-2 text-center">SE Ranking</span>
                    </div>
                    {shownMatrix.map((m) => {
                      const cells = [
                        matrixCellStyle(hasGsc ? m.google.position : null),
                        matrixCellStyle(m.bing.position),
                        matrixCellStyle(m.ser.position),
                      ];
                      return (
                        <button
                          key={m.key}
                          type="button"
                          onClick={() => openTerm(m.key)}
                          className="grid w-full cursor-pointer grid-cols-[minmax(0,1fr)_84px_84px_84px] border-b border-[#f1f2f3] bg-white text-left text-[13px] last:border-b-0 hover:bg-[#f8f8f8]"
                        >
                          <span className="truncate px-3 py-2 text-[#171a22]">{m.term}</span>
                          {cells.map((c, idx) => (
                            <span
                              key={idx}
                              className="py-2 text-center text-xs font-semibold tabular-nums"
                              style={{ background: c.bg, color: c.fg }}
                            >
                              {c.text}
                            </span>
                          ))}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="space-y-4">
                  <div className="flex flex-col gap-3 rounded-xl border border-[#ececec] bg-white p-4">
                    <div>
                      <div className="font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">
                        Where the terms rank
                      </div>
                      <div className="text-xs text-[#7a838c]">Google position · this period vs. before</div>
                    </div>
                    <div className="space-y-3">
                      {distRows.map((d) => (
                        <div key={d.key} className="grid grid-cols-[84px_minmax(0,1fr)_56px] items-center gap-2.5 text-[13px]">
                          <span className="text-[#171a22]">{d.label}</span>
                          <div className="flex flex-col gap-1">
                            <span className="block h-2 overflow-hidden rounded bg-[#eef0f1]">
                              <span className="block h-full" style={{ width: d.w, background: d.color }} />
                            </span>
                            <span className="block h-[3px] overflow-hidden rounded bg-[#f4f5f5]">
                              <span className="block h-full bg-[#c5cdd2]" style={{ width: d.pw }} />
                            </span>
                          </div>
                          <span className="text-right text-[#4a5560] tabular-nums">
                            <strong className="text-[#0a0c0f]">{hasGsc ? d.n : "—"}</strong> / {hasGsc ? d.p : "—"}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="flex flex-col gap-3 rounded-xl border border-[#ececec] bg-white p-4">
                    <div>
                      <div className="font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">By topic</div>
                      <div className="text-xs text-[#7a838c]">Share of each topic&apos;s terms on Google page one</div>
                    </div>
                    <div className="space-y-1">
                      {topicStats.map((t) => (
                        <button
                          key={t.id}
                          type="button"
                          onClick={() => {
                            setTopicFilter(t.id);
                            setView("terms");
                          }}
                          className="-mx-1.5 flex w-[calc(100%+12px)] cursor-pointer flex-col gap-1.5 rounded-lg p-1.5 text-left text-[13px] hover:bg-[#f8f8f8]"
                        >
                          <div className="flex w-full items-baseline justify-between gap-2.5">
                            <span className="truncate font-semibold text-[#0a0c0f]">{t.name}</span>
                            <span className="flex-none whitespace-nowrap text-[#4a5560] tabular-nums">
                              <strong className="text-[#0a0c0f]">{hasGsc ? t.p1 : "—"}</strong> of {t.n} · avg {hasGsc ? t.avg : "—"}
                            </span>
                          </div>
                          <span className="block h-1.5 w-full overflow-hidden rounded bg-[#eef0f1]">
                            <span className="block h-full bg-[#00a99d]" style={{ width: `${hasGsc ? t.share : 0}%` }} />
                          </span>
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              </div>

              <div className="flex flex-col gap-1.5 rounded-xl border border-[#ececec] bg-white p-4">
                <div className="flex items-baseline justify-between gap-2">
                  <div className="font-[var(--font-heading)] text-base font-bold text-[#0a0c0f]">Biggest moves</div>
                  <span className="text-xs text-[#7a838c]">Half a position or more, either engine</span>
                </div>
                {mergedMoves.length === 0 ? (
                  <p className="py-3 text-[13px] text-[#7a838c]">No half-position moves in this period.</p>
                ) : (
                  mergedMoves.map((m) => {
                    const up = m.delta > 0;
                    return (
                      <button
                        key={`${m.key}-${m.src}`}
                        type="button"
                        onClick={() => openTerm(m.key)}
                        className="grid cursor-pointer grid-cols-[minmax(0,1fr)_56px_110px_64px] items-center gap-2.5 border-b border-[#f1f2f3] px-0.5 py-2 text-left text-[13px] last:border-b-0 hover:bg-[#f8f8f8]"
                      >
                        <span className="truncate font-semibold text-[#0a0c0f]">{m.term}</span>
                        <span className="justify-self-start rounded-full bg-[#f1f3f4] px-2 py-0 text-[10px] font-bold text-[#4a5560]">
                          {m.src}
                        </span>
                        <span className="text-right text-[#7a838c] tabular-nums">
                          #{m.from} → <strong className="text-[#0a0c0f]">#{m.to}</strong>
                        </span>
                        <span
                          className="text-right font-bold tabular-nums"
                          style={{ color: up ? "#00857b" : "oklch(0.52 0.17 25)" }}
                        >
                          {up ? "▲" : "▼"} {Math.abs(m.delta)}
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            </div>
          </div>
        </div>
      ) : (
        /* Terms split-view workbench */
        <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
          <aside className="flex w-full flex-none flex-col border-b border-[#e8e8e8] bg-white lg:w-[450px] lg:border-b-0 lg:border-r xl:w-[470px]">
            <div className="flex flex-col gap-2.5 border-b border-[#eef0f1] px-4 py-3">
              <div className="flex items-center gap-2 rounded-[10px] border border-[#e3e6e8] px-3">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#7a838c" strokeWidth="2.2" strokeLinecap="round" aria-hidden>
                  <circle cx="11" cy="11" r="7" />
                  <path d="m20 20-3.5-3.5" />
                </svg>
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Find a term"
                  aria-label="Find a term"
                  className="flex-1 bg-transparent py-2 text-[13px] text-[#171a22] placeholder:text-[#7a838c] focus:outline-none"
                />
              </div>

              <div className="flex flex-wrap gap-1.5">
                {topicFilter ? (
                  <button
                    type="button"
                    onClick={() => setTopicFilter("")}
                    className="flex-none cursor-pointer whitespace-nowrap rounded-full border border-[#00a99d] bg-[#e6f7f5] px-2.5 py-1 text-[11px] font-semibold text-[#00665f]"
                  >
                    {activeTopicName} ×
                  </button>
                ) : null}

                {(
                  [
                    { id: "all", label: "All", count: filterCounts.all },
                    { id: "p1", label: "Page one", count: filterCounts.p1 },
                    { id: "mv", label: "Moved", count: filterCounts.mv },
                    { id: "dis", label: "Sources differ", count: filterCounts.dis },
                    { id: "ns", label: "Not showing", count: filterCounts.ns },
                  ] as const
                ).map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    onClick={() => setFilter(f.id)}
                    className={`flex-none cursor-pointer whitespace-nowrap rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                      filter === f.id
                        ? "border-[#223540] bg-[#223540] text-white"
                        : "border-[#e3e6e8] bg-white text-[#4a5560] hover:text-[#0a0c0f]"
                    }`}
                  >
                    {f.label} <span className="font-medium opacity-65">{f.count}</span>
                  </button>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-[minmax(0,1fr)_62px_62px_56px] gap-2 border-b border-[#f1f2f3] px-4 py-2 text-[10px] font-bold uppercase tracking-[0.1em] text-[#909a9f]">
              <span>Term</span>
              <span className="text-right">Google</span>
              <span className="text-right">Bing</span>
              <span className="text-right">Move</span>
            </div>

            <div className="flex-1 overflow-y-auto">
              {filteredTerms.length === 0 ? (
                <div className="px-4 py-8 text-center text-[13px] text-[#7a838c]">No terms match.</div>
              ) : (
                filteredTerms.map((t) => {
                  const selected = selectedTerm?.key === t.key;
                  const differ = isSourcesDiffer(t);
                  const mv = bestMove(t);
                  const gPos = hasGsc && t.google.position != null ? `#${t.google.position.toFixed(1)}` : "—";
                  const bPos = t.bing.position != null ? `#${t.bing.position.toFixed(1)}` : "—";
                  const mvTxt = mv != null && Math.abs(mv) >= 0.5 ? `${mv > 0 ? "▲" : "▼"} ${Math.abs(mv).toFixed(1)}` : "—";

                  return (
                    <button
                      key={t.key}
                      type="button"
                      onClick={() => {
                        setRemoveError(null);
                        setSelectedTermKey(t.key);
                      }}
                      style={selected ? { boxShadow: "inset 3px 0 0 #00a99d" } : undefined}
                      className={`grid w-full cursor-pointer grid-cols-[minmax(0,1fr)_62px_62px_56px] items-center gap-2 border-b border-[#f1f2f3] px-4 py-2.5 text-left transition-colors ${
                        selected ? "bg-[#eef8f7]" : "bg-white hover:bg-[#f8f8f8]"
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate text-[13px] font-semibold text-[#0a0c0f]">{t.term}</span>
                          {differ ? (
                            <span
                              title="Google and Bing are 5+ positions apart"
                              className="rounded-full bg-[oklch(0.97_0.045_85)] px-1.5 py-0 text-[10px] font-bold text-[oklch(0.42_0.1_65)]"
                            >
                              Sources differ
                            </span>
                          ) : null}
                        </div>
                        <div className="truncate text-[11px] text-[#7a838c]">
                          {t.bucket}
                          {t.volume != null ? ` · ${t.volume.toLocaleString("en-US")}/mo` : ""}
                        </div>
                      </div>
                      <span
                        className={`text-right text-[13px] tabular-nums ${
                          hasGsc && t.google.position != null && t.google.position <= 10
                            ? "font-bold text-[#00857b]"
                            : "font-semibold text-[#4a5560]"
                        }`}
                      >
                        {gPos}
                      </span>
                      <span className="text-right text-[13px] text-[#4a5560] tabular-nums">{bPos}</span>
                      <span
                        className="text-right text-xs font-bold tabular-nums"
                        style={{
                          color:
                            mv != null && Math.abs(mv) >= 0.5
                              ? mv > 0
                                ? "#00857b"
                                : "oklch(0.52 0.17 25)"
                              : "#909a9f",
                        }}
                      >
                        {mvTxt}
                      </span>
                    </button>
                  );
                })
              )}
            </div>
          </aside>

          {/* Right term detail */}
          {selectedTerm ? (
            <div className="min-w-0 flex-1 overflow-y-auto bg-[#f6f7f7]">
              <div className="flex flex-wrap items-start justify-between gap-5 border-b border-[#e8e8e8] bg-white px-7 py-4.5">
                <div className="min-w-0">
                  <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
                    {selectedTerm.bucket}
                  </div>
                  <h2 className="font-[var(--font-heading)] text-[22px] font-bold text-[#0a0c0f]">
                    “{selectedTerm.term}”
                  </h2>
                  <div className="mt-0.5 text-[13px] text-[#4a5560]">
                    {selectedTerm.volume != null
                      ? `${selectedTerm.volume.toLocaleString("en-US")} searches a month`
                      : "Volume not measured"}
                    {detail?.pages[0]?.url ? (
                      <>
                        {" "}
                        · ranking page{" "}
                        <a
                          href={detail.pages[0].url}
                          target="_blank"
                          rel="noreferrer"
                          className="font-semibold text-[#00a99d] hover:underline"
                        >
                          {shortPath(detail.pages[0].url)}
                        </a>
                      </>
                    ) : selectedTerm.ser.url ? (
                      <>
                        {" "}
                        · ranking page{" "}
                        <a
                          href={selectedTerm.ser.url}
                          target="_blank"
                          rel="noreferrer"
                          className="font-semibold text-[#00a99d] hover:underline"
                        >
                          {shortPath(selectedTerm.ser.url)}
                        </a>
                      </>
                    ) : null}
                  </div>
                </div>

                <div className="flex flex-none flex-col items-end gap-2">
                  <Link
                    href={`/${client.slug}/engine?term=${encodeURIComponent(selectedTerm.term)}`}
                    className="rounded-full bg-[#223540] px-4 py-2 text-[13px] font-semibold text-white transition-colors hover:bg-[#00a99d]"
                  >
                    Diagnose in Decision engine
                  </Link>
                  <button
                    type="button"
                    disabled={removingKey === selectedTerm.key}
                    onClick={() => handleRemoveTerm(selectedTerm as SvTermWithId)}
                    className="cursor-pointer text-xs font-semibold text-[#7a838c] hover:text-[#171a22] disabled:opacity-50"
                  >
                    {removingKey === selectedTerm.key ? "Removing…" : "Remove from watchlist"}
                  </button>
                  {removeError ? (
                    <p role="alert" className="text-right text-xs font-medium text-red-700">
                      {removeError}
                    </p>
                  ) : null}
                </div>
              </div>

              <div className="space-y-3.5 px-7 py-4.5 pb-8">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  {/* Google cell */}
                  <div className="flex flex-col gap-1 rounded-xl border border-[#ececec] bg-white px-4 py-3.5">
                    <div className="text-xs font-semibold text-[#7a838c]">Google position</div>
                    <div className="font-[var(--font-heading)] text-[26px] font-bold text-[#0a0c0f] tabular-nums">
                      {hasGsc && selectedTerm.google.position != null
                        ? `#${selectedTerm.google.position.toFixed(1)}`
                        : "—"}
                    </div>
                    {(() => {
                      const d = hasGsc
                        ? deltaDisplay(selectedTerm.google.position, selectedTerm.google.position_before, { lowerIsBetter: true })
                        : { text: "no data", color: "#7a838c" };
                      return (
                        <div className="text-xs font-semibold" style={{ color: d.color }}>
                          {d.text}
                        </div>
                      );
                    })()}
                    <div className="text-xs text-[#7a838c] tabular-nums">
                      {hasGsc
                        ? `${selectedTerm.google.impressions.toLocaleString("en-US")} impr · ${selectedTerm.google.clicks.toLocaleString("en-US")} clicks`
                        : "Search Console not connected"}
                    </div>
                  </div>

                  {/* Bing cell */}
                  <div className="flex flex-col gap-1 rounded-xl border border-[#ececec] bg-white px-4 py-3.5">
                    <div className="text-xs font-semibold text-[#7a838c]">Bing position</div>
                    <div className="font-[var(--font-heading)] text-[26px] font-bold text-[#0a0c0f] tabular-nums">
                      {selectedTerm.bing.position != null ? `#${selectedTerm.bing.position.toFixed(1)}` : "—"}
                    </div>
                    {(() => {
                      const d = deltaDisplay(selectedTerm.bing.position, selectedTerm.bing.position_before, { lowerIsBetter: true });
                      return (
                        <div className="text-xs font-semibold" style={{ color: d.color }}>
                          {d.text}
                        </div>
                      );
                    })()}
                    <div className="text-xs text-[#7a838c] tabular-nums">
                      {selectedTerm.bing.impressions > 0
                        ? `${selectedTerm.bing.impressions.toLocaleString("en-US")} impr · ${selectedTerm.bing.clicks.toLocaleString("en-US")} clicks`
                        : data.sources.bing_through
                          ? `Latest week: ${shortDate(data.sources.bing_through)}`
                          : "No Bing data"}
                    </div>
                  </div>

                  {/* SE Ranking cell */}
                  <div className="flex flex-col gap-1 rounded-xl border border-[#ececec] bg-white px-4 py-3.5">
                    <div className="text-xs font-semibold text-[#7a838c]">SE Ranking check</div>
                    <div className="font-[var(--font-heading)] text-[26px] font-bold text-[#0a0c0f] tabular-nums">
                      {selectedTerm.ser.position != null ? `#${selectedTerm.ser.position}` : "—"}
                    </div>
                    {(() => {
                      const d = deltaDisplay(selectedTerm.ser.position, selectedTerm.ser.position_start, { lowerIsBetter: true });
                      return (
                        <div className="text-xs font-semibold" style={{ color: d.color }}>
                          {d.text}
                        </div>
                      );
                    })()}
                    <div className="text-xs text-[#7a838c]">
                      {data.sources.ser_to ? `Checked ${shortDate(data.sources.ser_to)}` : "Not tracked"}
                      {data.rank_engine ? ` · ${data.rank_engine.name ?? `engine ${data.rank_engine.site_engine_id}`}` : ""}
                    </div>
                  </div>
                </div>

                {isSourcesDiffer(selectedTerm) ? (
                  <div className="rounded-[10px] bg-[oklch(0.97_0.045_85)] px-3.5 py-2.5 text-[13px] text-[#171a22]">
                    <strong className="text-[oklch(0.42_0.1_65)]">
                      Google and Bing disagree
                      {posGap(selectedTerm) != null ? ` by ${posGap(selectedTerm)!.toFixed(1)} positions` : ""}.
                    </strong>{" "}
                    This is worth a look, not an error in either source. It often means the engines rank different pages for this term.
                  </div>
                ) : null}

                <TermWeeklyChart weeks={data.weeks} trend={selectedTerm.trend} />

                {detailLoading ? (
                  <div className="rounded-xl border border-[#ececec] bg-white p-4 text-xs text-[#7a838c]">
                    Loading ranking pages, competitors, and SERP snapshot…
                  </div>
                ) : (
                  <>
                    {detail && (detail.pages.length > 0 || detail.competitors.length > 0) ? (
                      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                        {detail.pages.length > 0 ? (
                          <div className="rounded-xl border border-[#ececec] bg-white p-4">
                            <div className="font-[var(--font-heading)] text-[14px] font-bold text-[#0a0c0f]">
                              Ranking pages (Google)
                            </div>
                            <div className="mt-2 divide-y divide-[#f1f2f3]">
                              {detail.pages.slice(0, 5).map((p) => (
                                <div key={p.url} className="flex items-center justify-between gap-2 py-1.5 text-xs">
                                  <a
                                    href={p.url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="truncate text-[#171a22] hover:text-[#00857b] hover:underline"
                                  >
                                    {shortPath(p.url)}
                                  </a>
                                  <span className="flex-none text-[#7a838c] tabular-nums">
                                    {p.position != null ? `#${p.position.toFixed(1)}` : "—"} · {p.clicks} clk
                                  </span>
                                </div>
                              ))}
                            </div>
                          </div>
                        ) : null}

                        {detail.competitors.length > 0 ? (
                          <div className="rounded-xl border border-[#ececec] bg-white p-4">
                            <div className="font-[var(--font-heading)] text-[14px] font-bold text-[#0a0c0f]">
                              Top SERP competitors
                            </div>
                            <div className="mt-2 divide-y divide-[#f1f2f3]">
                              {detail.competitors.slice(0, 5).map((c) => (
                                <div key={`${c.domain}-${c.position}`} className="flex items-center justify-between gap-2 py-1.5 text-xs">
                                  <span className="truncate font-medium text-[#171a22]">{c.domain}</span>
                                  <span className="flex-none font-semibold text-[#4a5560] tabular-nums">#{c.position}</span>
                                </div>
                              ))}
                            </div>
                          </div>
                        ) : null}
                      </div>
                    ) : null}

                    {detail ? (
                      <div className="rounded-xl border border-[#ececec] bg-white p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
                              DataForSEO SERP snapshot
                            </div>
                            <div className="font-[var(--font-heading)] text-[15px] font-bold text-[#0a0c0f]">
                              Live search results &amp; People Also Ask
                            </div>
                          </div>
                          {detail.serp ? (
                            <div className="flex flex-wrap items-center gap-1.5">
                              {detail.serp.reading?.read ? (
                                <span className="rounded-full bg-[#e6f7f5] px-2.5 py-0.5 text-[11px] font-semibold text-[#00665f]">
                                  Intent: {detail.serp.reading.name}
                                </span>
                              ) : null}
                              <span className="rounded-full bg-[#f1f3f4] px-2.5 py-0.5 text-[11px] font-semibold text-[#4a5560]">
                                Pulled {shortDate(detail.serp.pulled_on)}
                              </span>
                            </div>
                          ) : null}
                        </div>

                        {(() => {
                          const serp = detail.serp;
                          const featureList = Array.from(
                            new Set([...(serp?.features ?? []), ...(serp?.item_types ?? [])].filter(Boolean)),
                          );
                          const holderEntries = Object.entries(serp?.holders ?? {}).filter(
                            ([, domains]) => Array.isArray(domains) && domains.length > 0,
                          );
                          const hasContent =
                            Boolean(serp) &&
                            (featureList.length > 0 ||
                              holderEntries.length > 0 ||
                              (serp?.questions.length ?? 0) > 0 ||
                              (serp?.results.length ?? 0) > 0);

                          if (!serp || !hasContent) {
                            return (
                              <div className="mt-3 rounded-[10px] border border-dashed border-[#d3d7d9] bg-[#f8f8f8] px-4 py-3 text-xs text-[#4a5560]">
                                No DataForSEO SERP snapshot has been pulled for &ldquo;{selectedTerm.term}&rdquo; yet. Open it in the Decision engine to fetch live organic results, SERP features, and People Also Ask questions.
                              </div>
                            );
                          }

                          return (
                            <div className="mt-3 space-y-3.5">
                              {featureList.length > 0 ? (
                                <div>
                                  <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
                                    SERP features
                                  </div>
                                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                                    {featureList.map((f) => (
                                      <span
                                        key={f}
                                        className="rounded-full bg-[#e6f7f5] px-2.5 py-0.5 text-[11px] font-semibold text-[#00665f]"
                                      >
                                        {f.replaceAll("_", " ")}
                                      </span>
                                    ))}
                                  </div>
                                </div>
                              ) : null}

                              {holderEntries.length > 0 ? (
                                <div>
                                  <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
                                    Feature holders
                                  </div>
                                  <div className="mt-1.5 flex flex-wrap gap-2">
                                    {holderEntries.map(([feature, domains]) => (
                                      <div
                                        key={feature}
                                        className="rounded-[10px] border border-[#ececec] bg-[#f8f8f8] px-3 py-1.5 text-xs"
                                      >
                                        <span className="font-semibold text-[#171a22]">
                                          {feature.replaceAll("_", " ")}:
                                        </span>{" "}
                                        <span className="text-[#4a5560]">{domains.join(", ")}</span>
                                      </div>
                                    ))}
                                  </div>
                                </div>
                              ) : null}

                              {serp.questions.length > 0 ? (
                                <div>
                                  <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
                                    People Also Ask ({serp.questions.length})
                                  </div>
                                  <ul className="mt-1.5 space-y-1.5">
                                    {serp.questions.map((q) => (
                                      <li
                                        key={q}
                                        className="flex items-start gap-2 rounded-[10px] border border-[#ececec] bg-[#f8f8f8] px-3 py-2 text-xs text-[#171a22]"
                                      >
                                        <span className="mt-0.5 rounded-full bg-[#e6f7f5] px-2 py-0 text-[10px] font-bold text-[#00665f]">
                                          PAA
                                        </span>
                                        <span>{q}</span>
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              ) : null}

                              {serp.results.length > 0 ? (
                                <div>
                                  <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
                                    Top organic results ({serp.results.length})
                                  </div>
                                  <div className="mt-1.5 overflow-hidden rounded-[10px] border border-[#ececec]">
                                    {serp.results.slice(0, 10).map((r) => (
                                      <div
                                        key={`${r.rank}-${r.url}`}
                                        className="flex items-start gap-3 border-b border-[#f1f2f3] bg-white px-3 py-2.5 text-xs last:border-b-0"
                                      >
                                        <span className="flex h-5 w-5 flex-none items-center justify-center rounded-full bg-[#223540] text-[10px] font-bold text-white tabular-nums">
                                          {r.rank}
                                        </span>
                                        <div className="min-w-0 flex-1">
                                          <a
                                            href={r.url}
                                            target="_blank"
                                            rel="noreferrer"
                                            className="font-semibold text-[#0a0c0f] hover:text-[#00857b] hover:underline"
                                          >
                                            {r.title || r.domain}
                                          </a>
                                          <div className="truncate text-[11px] text-[#7a838c]">
                                            {r.domain} · {r.url}
                                          </div>
                                          {r.snippet ? (
                                            <p className="mt-0.5 line-clamp-2 text-[11px] text-[#4a5560]">{r.snippet}</p>
                                          ) : null}
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                </div>
                              ) : null}
                            </div>
                          );
                        })()}
                      </div>
                    ) : null}
                  </>
                )}
              </div>
            </div>
          ) : (
            <div className="flex flex-1 items-center justify-center p-8 text-sm text-[#4a5560]">
              Select a term on the left to inspect its rankings.
            </div>
          )}
        </div>
      )}

    </section>
  );
}
