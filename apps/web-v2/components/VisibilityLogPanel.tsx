"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { createContext, useContext, useEffect, useState, useTransition } from "react";

import {
  logVisibilityCheckAction,
  updateVisibilityCheckAction,
  visibilityChecksAction,
  type VisibilityCheckEntry,
} from "@/app/(app)/[clientSlug]/search-visibility/actions";

export type VisibilityCheckFields = {
  nextCheckDate: string;
  searchNotes: string;
  llmNotes: string;
  nextSteps: string;
};

export function formatVisibilityCheckNotes(fields: VisibilityCheckFields): string {
  const parts: string[] = [];
  if (fields.nextCheckDate.trim()) parts.push(`Next check: ${fields.nextCheckDate.trim()}`);
  if (fields.searchNotes.trim()) parts.push(`Search visibility:\n${fields.searchNotes.trim()}`);
  if (fields.llmNotes.trim()) parts.push(`LLM visibility:\n${fields.llmNotes.trim()}`);
  if (fields.nextSteps.trim()) parts.push(`Next steps:\n${fields.nextSteps.trim()}`);
  return parts.join("\n\n");
}

export function parseVisibilityCheckNotes(raw: string | null | undefined): VisibilityCheckFields {
  const empty: VisibilityCheckFields = { nextCheckDate: "", searchNotes: "", llmNotes: "", nextSteps: "" };
  if (!raw) return empty;
  const text = raw.trim();
  const nextMatch = text.match(/^Next check:\s*(\d{4}-\d{2}-\d{2})/m);
  const nextCheckDate = nextMatch ? nextMatch[1] : "";

  const extractSection = (label: string, stopLabels: string[]) => {
    const startRe = new RegExp(`^${label}:\\s*\\n?`, "m");
    const m = startRe.exec(text);
    if (!m) return "";
    const rest = text.slice(m.index + m[0].length);
    let endIdx = rest.length;
    for (const stop of stopLabels) {
      const sRe = new RegExp(`\\n\\n${stop}:`, "m");
      const sm = sRe.exec(rest);
      if (sm && sm.index < endIdx) endIdx = sm.index;
    }
    return rest.slice(0, endIdx).trim();
  };

  const searchNotes = extractSection("Search visibility", ["LLM visibility", "Next steps"]);
  const llmNotes = extractSection("LLM visibility", ["Next steps"]);
  const nextSteps = extractSection("Next steps", []);

  if (!searchNotes && !llmNotes && !nextSteps && !nextCheckDate) {
    return { ...empty, searchNotes: text };
  }
  return { nextCheckDate, searchNotes, llmNotes, nextSteps };
}

/** Today on the person's own calendar, not UTC's: in the evening in the US the two differ. */
export function todayIso(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function addDaysIso(iso: string, days: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const next = new Date(y, m - 1, d + days);
  return `${next.getFullYear()}-${String(next.getMonth() + 1).padStart(2, "0")}-${String(next.getDate()).padStart(2, "0")}`;
}

const longDate = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });

/** What a screen asks the panel for: a logged check to edit, or (with none) the log being written now. */
export type VisibilityLogRequest = { nonce: number; clientId: string; entry?: VisibilityCheckEntry; defaultSummary?: string };

type VisibilityLogContextValue = {
  /** False where there is no client to log against. */
  available: boolean;
  open: boolean;
  /** Saves made since the page was opened: a screen uses it to show that a check was logged. */
  saves: number;
  openLog: (opts?: { entry?: VisibilityCheckEntry; defaultSummary?: string }) => void;
  /** A logged check was removed: the panel must stop editing it. */
  forget: (id: string) => void;
};

const VisibilityLogContext = createContext<VisibilityLogContextValue>({
  available: false,
  open: false,
  saves: 0,
  openLog: () => {},
  forget: () => {},
});

export const VisibilityLogProvider = VisibilityLogContext.Provider;
export const useVisibilityLog = () => useContext(VisibilityLogContext);

/**
 * The visibility log, docked beside the page. It belongs to the shell, not to one screen, so it stays open with what was typed
 * while the person moves between Search visibility and LLM visibility. Once saved it keeps the same log open: saving again
 * changes that log and does not write another.
 */
export function VisibilityLogPanel({
  open,
  request,
  forgottenId,
  clientId,
  clientSlug,
  onClose,
  onSaved,
}: {
  open: boolean;
  request: VisibilityLogRequest;
  forgottenId: string | null;
  clientId: string;
  clientSlug: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const router = useRouter();
  const [entryId, setEntryId] = useState<string | null>(null);
  const [date, setDate] = useState(todayIso);
  const [nextCheckDate, setNextCheckDate] = useState(() => addDaysIso(todayIso(), 30));
  const [summary, setSummary] = useState("");
  const [searchNotes, setSearchNotes] = useState("");
  const [llmNotes, setLlmNotes] = useState("");
  const [nextSteps, setNextSteps] = useState("");
  const [dirty, setDirty] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [pending, startSave] = useTransition();

  const load = (entry: VisibilityCheckEntry) => {
    const fields = parseVisibilityCheckNotes(entry.notes);
    setEntryId(entry.id);
    setDate(entry.date);
    setNextCheckDate(fields.nextCheckDate);
    setSummary(entry.description);
    setSearchNotes(fields.searchNotes);
    setLlmNotes(fields.llmNotes);
    setNextSteps(fields.nextSteps);
    setDirty(false);
    setError(null);
    setSavedAt(null);
  };
  const blank = (defaultSummary?: string) => {
    const today = todayIso();
    setEntryId(null);
    setDate(today);
    setNextCheckDate(addDaysIso(today, 30));
    setSummary(defaultSummary || `Visibility check (${longDate(today)})`);
    setSearchNotes("");
    setLlmNotes("");
    setNextSteps("");
    setDirty(false);
    setError(null);
    setSavedAt(null);
  };

  // Each request from a screen. One naming a logged check opens that check. One naming none keeps the log already in the
  // panel; with nothing in the panel it opens today's log when there is one, so a second look on the same day adds to it.
  useEffect(() => {
    if (request.entry) {
      load(request.entry);
      return;
    }
    if (entryId || dirty) return;
    blank(request.defaultSummary);
    let live = true;
    setLoading(true);
    void visibilityChecksAction(clientId).then((entries) => {
      if (!live) return;
      setLoading(false);
      const todays = entries.find((e) => e.date === todayIso());
      if (todays) load(todays);
    });
    return () => {
      live = false;
    };
    // Only a new request starts this: the fields it reads are the ones it is about to replace.
  }, [request.nonce]);

  useEffect(() => {
    if (forgottenId && forgottenId === entryId) blank();
  }, [forgottenId]);

  if (!open) return null;

  const edit = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setDirty(true);
    setSavedAt(null);
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const headline = summary.trim();
    if (headline.length < 3) {
      setError("Please enter a short headline (at least 3 characters).");
      return;
    }
    const notes = formatVisibilityCheckNotes({ nextCheckDate, searchNotes, llmNotes, nextSteps });
    startSave(async () => {
      const res = entryId
        ? await updateVisibilityCheckAction(clientId, entryId, date, headline, notes)
        : await logVisibilityCheckAction(clientId, date, headline, undefined, notes);
      if (!res.ok) {
        setError(res.error);
        return;
      }
      setEntryId(res.id);
      setDirty(false);
      setSavedAt(new Date().toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }));
      onSaved();
      router.refresh();
    });
  };

  const field = "mt-1 w-full rounded-[10px] border border-[#e3e6e8] px-3 py-2 text-sm text-[#171a22]";
  const label = "text-xs font-semibold text-[#223540]";

  return (
    <aside
      aria-label="Visibility log"
      className="fixed right-0 top-0 z-30 flex h-screen w-[400px] max-w-full shrink-0 flex-col border-l border-[#e8e8e8] bg-white shadow-xl xl:sticky xl:z-auto xl:shadow-none"
    >
      <div className="flex items-start justify-between gap-4 border-b border-[#e8e8e8] px-5 py-4">
        <div>
          <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">Search &amp; LLM visibility</div>
          <h2 className="mt-0.5 font-[var(--font-heading)] text-xl font-bold text-[#0a0c0f]">
            {entryId ? "Visibility log" : "Log visibility check"}
          </h2>
          <p className="mt-0.5 text-xs text-[#4a5560]">
            {entryId
              ? `The log for ${longDate(date)}. Saving updates it; it stays open as you move between screens.`
              : "Note what you see as you go. It stays open as you move between Search and LLM visibility."}
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close visibility log"
          className="cursor-pointer rounded-full border border-[#e3e6e8] px-2.5 py-1 text-xs font-semibold text-[#4a5560] hover:text-[#0a0c0f]"
        >
          ✕
        </button>
      </div>

      <form onSubmit={handleSubmit} className="flex min-h-0 flex-1 flex-col">
        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs font-semibold">
            <Link href={`/${clientSlug}/search-visibility`} className="text-[#00857b] hover:underline">
              Search visibility →
            </Link>
            <Link href={`/${clientSlug}/llm`} className="text-[#00857b] hover:underline">
              LLM visibility →
            </Link>
            {entryId ? (
              <button
                type="button"
                onClick={() => blank(request.defaultSummary)}
                className="ml-auto cursor-pointer text-[#4a5560] hover:text-[#0a0c0f] hover:underline"
              >
                Start a new log
              </button>
            ) : null}
          </div>

          {error ? (
            <p role="alert" className="rounded-lg bg-red-50 p-3 text-xs text-red-800">
              {error}
            </p>
          ) : null}

          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className={label}>Check date</span>
              <input type="date" required value={date} onChange={(e) => edit(setDate)(e.target.value)} className={field} />
            </label>
            <label className="block">
              <span className={label}>Next check date</span>
              <input type="date" value={nextCheckDate} onChange={(e) => edit(setNextCheckDate)(e.target.value)} className={field} />
            </label>
          </div>

          <label className="block">
            <span className={label}>Summary headline</span>
            <input
              type="text"
              required
              value={summary}
              onChange={(e) => edit(setSummary)(e.target.value)}
              placeholder="e.g. Monthly visibility check — Nov 2026"
              className={field}
            />
          </label>

          <label className="block">
            <span className={label}>Search visibility observations</span>
            <textarea
              rows={6}
              value={searchNotes}
              onChange={(e) => edit(setSearchNotes)(e.target.value)}
              placeholder="GSC & Bing ranking shifts, page-one movers, new unsung heroes..."
              className={field}
            />
          </label>

          <label className="block">
            <span className={label}>LLM visibility observations</span>
            <textarea
              rows={6}
              value={llmNotes}
              onChange={(e) => edit(setLlmNotes)(e.target.value)}
              placeholder="ChatGPT, Claude, Gemini, Perplexity mentions & citations..."
              className={field}
            />
          </label>

          <label className="block">
            <span className={label}>Focus for next check (projection)</span>
            <textarea
              rows={4}
              value={nextSteps}
              onChange={(e) => edit(setNextSteps)(e.target.value)}
              placeholder="What to watch or improve before the next visibility check..."
              className={field}
            />
          </label>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-[#eef0f1] px-5 py-3">
          <div className="min-w-0 text-xs">
            <div className="truncate text-[#4a5560]" aria-live="polite">
              {loading ? "Looking for today's log…" : dirty ? "Changes not saved" : savedAt ? `Saved ${savedAt} ✓` : entryId ? "Saved" : ""}
            </div>
            <Link href={`/${clientSlug}/visibility-logs`} className="font-semibold text-[#00857b] hover:underline">
              All visibility logs →
            </Link>
          </div>
          <button
            type="submit"
            disabled={pending || loading}
            className="flex-none cursor-pointer rounded-full bg-[#223540] px-4 py-2 text-xs font-semibold text-white hover:bg-[#00a99d] disabled:opacity-60"
          >
            {pending ? "Saving…" : entryId ? "Update log" : "Save log"}
          </button>
        </div>
      </form>
    </aside>
  );
}
