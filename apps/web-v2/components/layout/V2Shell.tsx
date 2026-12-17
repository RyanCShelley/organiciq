"use client";

import { ChevronRight, MessageSquare } from "lucide-react";
import { useParams, usePathname } from "next/navigation";
import { useCallback, useLayoutEffect, useMemo, useState } from "react";

import { AskPanel } from "@/components/layout/AskPanel";
import { locate, suggestionsFor } from "@/components/layout/nav-config";
import { Sidebar } from "@/components/layout/Sidebar";
import { VisibilityLogPanel, VisibilityLogProvider, type VisibilityLogRequest } from "@/components/VisibilityLogPanel";
import type { Client } from "@/lib/api";

const ASK_KEY = "oiq-ask-open";

export function V2Shell({
  clients,
  userEmail,
  isAdmin = false,
  signOutAction,
  children,
}: {
  clients: Client[];
  userEmail?: string | null;
  isAdmin?: boolean;
  signOutAction: () => Promise<void>;
  children: React.ReactNode;
}) {
  const { clientSlug } = useParams<{ clientSlug?: string }>();
  const pathname = usePathname();
  const [ask, setAsk] = useState(false);
  // Before the first paint, so a panel left open does not flash shut and then open.
  useLayoutEffect(() => {
    try {
      setAsk(localStorage.getItem(ASK_KEY) === "1");
    } catch {
      /* closed until opened */
    }
  }, []);
  const setAskOpen = (open: boolean) => {
    setAsk(open);
    try {
      localStorage.setItem(ASK_KEY, open ? "1" : "0");
    } catch {
      /* kept for this visit only */
    }
  };

  const client = clients.find((c) => c.slug === clientSlug);
  const { group, page } = locate(pathname, clientSlug);

  // The visibility log is held here, above the screens, so it stays open with what was typed while the person moves from
  // Search visibility to LLM visibility and back.
  const clientId = client?.id ?? null;
  const [logRequest, setLogRequest] = useState<VisibilityLogRequest | null>(null);
  const [logOpen, setLogOpen] = useState(false);
  const [logSaves, setLogSaves] = useState<{ clientId: string; count: number } | null>(null);
  const [logForgotten, setLogForgotten] = useState<string | null>(null);
  const openLog = useCallback(
    (opts?: Pick<VisibilityLogRequest, "entry" | "defaultSummary">) => {
      if (!clientId) return;
      setLogRequest((prev) => ({ nonce: (prev?.nonce ?? 0) + 1, clientId, entry: opts?.entry, defaultSummary: opts?.defaultSummary }));
      setLogOpen(true);
    },
    [clientId],
  );
  // A log started for one client is not shown, or counted, on another.
  const liveRequest = logRequest && logRequest.clientId === clientId ? logRequest : null;
  const saves = logSaves && logSaves.clientId === clientId ? logSaves.count : 0;
  const logValue = useMemo(
    () => ({ available: clientId !== null, open: logOpen && liveRequest !== null, saves, openLog, forget: setLogForgotten }),
    [clientId, logOpen, liveRequest, saves, openLog],
  );

  return (
    <VisibilityLogProvider value={logValue}>
    <div className="flex min-h-screen">
      <Sidebar clients={clients} userEmail={userEmail} isAdmin={isAdmin} signOutAction={signOutAction} />
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex items-center gap-2 border-b border-[var(--border)] bg-white px-6 py-2.5 text-sm">
          <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-[var(--text-secondary)]">
            {client ? <span className="truncate">{client.client_name}</span> : null}
            {group ? <><ChevronRight size={14} aria-hidden /><span className="truncate">{group}</span></> : null}
            {page ? <><ChevronRight size={14} aria-hidden /><span className="truncate font-medium text-[var(--text-primary)]">{page}</span></> : null}
          </nav>
          <button
            type="button"
            aria-pressed={ask}
            onClick={() => setAskOpen(!ask)}
            className={`ml-auto flex items-center gap-2 rounded-full px-4 py-2 text-sm font-semibold shadow-sm ${ask ? "bg-[var(--brand-dark)] text-white" : "bg-[#00a99d] text-white hover:bg-[var(--brand-teal-hover)]"}`}
          >
            <MessageSquare size={16} aria-hidden /> Ask
          </button>
        </header>
        <main className="min-w-0 flex-1 overflow-x-auto p-8">{children}</main>
      </div>
      {client && liveRequest ? (
        <VisibilityLogPanel
          key={client.id}
          open={logOpen}
          request={liveRequest}
          forgottenId={logForgotten}
          clientId={client.id}
          clientSlug={client.slug}
          onClose={() => setLogOpen(false)}
          onSaved={() => setLogSaves((prev) => ({ clientId: client.id, count: (prev?.clientId === client.id ? prev.count : 0) + 1 }))}
        />
      ) : null}
      {ask ? <AskPanel clientId={client?.id ?? null} page={[client?.client_name, page].filter(Boolean).join(" · ") || "Organic IQ"} examples={suggestionsFor(pathname, clientSlug)} onClose={() => setAskOpen(false)} /> : null}
    </div>
    </VisibilityLogProvider>
  );
}
