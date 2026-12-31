"use client";

import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import {
  formatWorkspaceDate,
  selectWorkspaceClient,
  type CheckKey,
  type MetricKey,
  type RepullPreview,
  type WorkspaceClient,
  type WorkspaceFolder,
  type WorkspaceIndex,
  type WorkspaceReport,
} from "@/lib/workspace";

import styles from "./workspace.module.css";

type RequestOptions = { body?: unknown; signal?: AbortSignal };
export type WorkspaceTransport = <T>(params?: Record<string, string>, options?: RequestOptions) => Promise<T>;

const request: WorkspaceTransport = async <T,>(params?: Record<string, string>, options?: RequestOptions): Promise<T> => {
  const query = new URLSearchParams(params);
  const response = await fetch(`/api/workspace?${query}`, {
    method: options?.body === undefined ? "GET" : "POST",
    headers: options?.body === undefined ? undefined : { "Content-Type": "application/json" },
    body: options?.body === undefined ? undefined : JSON.stringify(options.body),
    signal: options?.signal,
    cache: "no-store",
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail;
    throw new Error(typeof detail === "string" ? detail : "The workspace request could not be completed.");
  }
  return response.json();
};

const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const metrics: [MetricKey, string][] = [
  ["clicks", "Google clicks"],
  ["impressions", "Google impressions"],
  ["visits", "Visits"],
  ["leads", "Leads"],
  ["lead_rate", "Lead rate"],
  ["paid_leads", "Paid leads · included in leads"],
];

function errorText(error: unknown) {
  return error instanceof Error ? error.message : "The workspace request could not be completed.";
}

export function Workspace({ initial, transport = request }: { initial: WorkspaceIndex; transport?: WorkspaceTransport }) {
  const [data, setData] = useState(initial);
  const [clientId, setClientId] = useState<string | null>(initial.clients[0]?.id ?? null);
  const [startCheck, setStartCheck] = useState(false);
  const [hideTarget, setHideTarget] = useState<string | null>(null);
  const [eligible, setEligible] = useState<WorkspaceClient[] | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const selected = selectWorkspaceClient(data.clients, clientId);
  const indexVersion = useRef(0);

  async function refresh() {
    const version = ++indexVersion.current;
    const next = await transport<WorkspaceIndex>();
    if (version === indexVersion.current) setData(next);
  }

  async function getEligible() {
    setPending(true);
    setError("");
    try {
      setEligible(await transport<WorkspaceClient[]>({ action: "eligible" }));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending(false);
    }
  }

  async function activate(client: WorkspaceClient) {
    const warning = data.single_client
      ? " This pilot has one client slot. Hiding this folder will not free the slot."
      : "";
    if (!window.confirm(`Enable ${client.name} (${client.domain})?${warning}`)) return;
    setPending(true);
    setError("");
    try {
      const enabled = await transport<WorkspaceClient>({ client: client.id, action: "activate" }, { body: null });
      indexVersion.current++;
      setData((current) => ({
        ...current,
        clients: selectWorkspaceClient(current.clients, enabled.id) ? current.clients : [...current.clients, enabled],
      }));
      setClientId(enabled.id);
      setStartCheck(true);
      setEligible(null);
      await refresh();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending(false);
    }
  }

  async function deactivate(client: WorkspaceClient) {
    setPending(true);
    setError("");
    try {
      await transport<{ ok: true }>({ client: client.id, action: "deactivate" }, { body: null });
      indexVersion.current++;
      setData((current) => ({
        ...current,
        clients: current.clients.filter((item) => item.id !== client.id),
      }));
      setClientId((id) => id === client.id ? null : id);
      setHideTarget(null);
      setEligible(null);
      await refresh();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className={styles.shell}>
      <header className={styles.header}>
        <div className={styles.headerContent}>
          <a href="/" className={styles.product}><span className={styles.mark} aria-hidden>IQ</span>Organic IQ</a>
          <div className={styles.cost}><span>Workspace</span><span>Chat this month <strong>{money.format(data.total_usd)}</strong></span></div>
        </div>
      </header>
      <div className={styles.layout}>
        <aside className={styles.sidebar} aria-label="Client folders">
          <h2>Client folders</h2>
          <div className={styles.clientList}>
            {data.clients.map((client) => (
              <button
                className={styles.client}
                type="button"
                key={client.id}
                aria-current={selected?.id === client.id ? "page" : undefined}
                onClick={() => { setStartCheck(false); setClientId(client.id); setEligible(null); setHideTarget(null); }}
              >
                <strong>{client.name}</strong><small>{client.domain}</small>
              </button>
            ))}
          </div>
          <button className={styles.button} type="button" aria-expanded={eligible !== null} disabled={pending} onClick={() => {
            if (eligible) setEligible(null);
            else void getEligible();
          }}>
            {pending ? "Working…" : eligible ? "Close client picker" : "Enable a client"}
          </button>
          {eligible && (
            <div className={styles.activateChoices} aria-label="Clients available to enable">
              {eligible.length ? eligible.map((client) => (
                <button className={styles.activateChoice} type="button" key={client.id} disabled={pending} onClick={() => void activate(client)}>
                  {client.name}<small>{client.domain}</small>
                </button>
              )) : <p className={styles.muted}>No other clients are available.</p>}
            </div>
          )}
          {selected && (
            <div className={styles.hideClient}>
              {hideTarget === selected.id ? (
                <div className={styles.confirmPanel} role="group" aria-label={`Hide ${selected.name}?`}>
                  <h3>Hide {selected.name}?</h3>
                  <p className={styles.muted}>Its data and chat history stay saved. You can enable it again later.</p>
                  <div className={styles.formRow}>
                    <button type="button" className={styles.button} disabled={pending} onClick={() => void deactivate(selected)}>Hide folder</button>
                    <button type="button" className={styles.button} disabled={pending} onClick={() => setHideTarget(null)}>Cancel</button>
                  </div>
                </div>
              ) : <button type="button" className={styles.link} disabled={pending} onClick={() => setHideTarget(selected.id)}>Hide this client</button>}
            </div>
          )}
          {error && <p className={styles.error} role="alert">{error}</p>}
          <a className={styles.link} href="/">Back to Organic IQ</a>
        </aside>
        <main className={styles.folder}>
          {selected ? (
            <Folder key={selected.id} client={selected} cap={data.cap_usd} initiallyCheck={startCheck} transport={transport} refreshIndex={refresh} />
          ) : (
            <section className={`${styles.panel} ${styles.empty}`}>
              <h1>{data.clients.length ? "Choose a client folder" : "Open a client folder"}</h1>
              <p className={styles.muted}>Enable an existing client to review its connections, report and chat.</p>
              <button type="button" className={`${styles.button} ${styles.primary}`} disabled={pending} onClick={() => void getEligible()}>
                Choose a client
              </button>
            </section>
          )}
        </main>
      </div>
    </div>
  );
}

function Folder({
  client, cap, initiallyCheck, transport, refreshIndex,
}: {
  client: WorkspaceClient;
  cap: number;
  initiallyCheck: boolean;
  transport: WorkspaceTransport;
  refreshIndex: () => Promise<void>;
}) {
  const [asOf, setAsOf] = useState("");
  const [dateDraft, setDateDraft] = useState("");
  const [checkOpen, setCheckOpen] = useState(initiallyCheck);
  return (
    <>
      <header className={styles.folderHeader}>
        <div><h1>{client.name}</h1><p className={styles.muted}>{client.domain}</p></div>
        <form className={styles.formRow} onSubmit={(event) => { event.preventDefault(); setAsOf(dateDraft); }}>
          <label className={styles.label} htmlFor="workspace-end">Report through
            <input id="workspace-end" className={styles.textField} type="date" min="2000-01-01" value={dateDraft} onChange={(event) => setDateDraft(event.target.value)} />
          </label>
          <button type="submit" className={styles.button}>Apply</button>
          {asOf && <button type="button" className={styles.button} onClick={() => { setDateDraft(""); setAsOf(""); }}>Latest</button>}
        </form>
      </header>
      <FolderData
        key={asOf}
        client={client}
        asOf={asOf}
        cap={cap}
        checkOpen={checkOpen}
        setCheckOpen={setCheckOpen}
        transport={transport}
        refreshIndex={refreshIndex}
      />
    </>
  );
}

function FolderData({
  client, asOf, cap, checkOpen, setCheckOpen, transport, refreshIndex,
}: {
  client: WorkspaceClient;
  asOf: string;
  cap: number;
  checkOpen: boolean;
  setCheckOpen: (value: boolean) => void;
  transport: WorkspaceTransport;
  refreshIndex: () => Promise<void>;
}) {
  const [folder, setFolder] = useState<WorkspaceFolder | null>(null);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const lifecycle = useRef<AbortController | null>(null);

  async function load(signal: AbortSignal) {
    const params: Record<string, string> = { client: client.id };
    if (asOf) params.as_of = asOf;
    const next = await transport<WorkspaceFolder>(params, { signal });
    if (!signal.aborted) {
      if (next.client.id !== client.id) throw new Error("The workspace returned an unexpected client.");
      setFolder(next);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    lifecycle.current = controller;
    void load(controller.signal).catch((err) => {
      if (!controller.signal.aborted) setError(errorText(err));
    });
    return () => { controller.abort(); lifecycle.current = null; };
    // Client and dates remount this component. Retry is the only in-place reload.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt]);

  const reload = async () => {
    if (lifecycle.current) await load(lifecycle.current.signal);
  };

  if (!folder) {
    return <section className={styles.panel}>
      {error ? (
        <>
          <p className={styles.error} role="alert">{error}</p>
          <button type="button" className={styles.button} onClick={() => { setError(""); setAttempt((value) => value + 1); }}>Try again</button>
        </>
      ) : <p className={styles.muted} role="status">Opening {client.name}…</p>}
    </section>;
  }

  return (
    <div className={styles.content}>
      <div className={styles.column}>
        <section className={styles.panel}>
          <div className={styles.chatHeader}>
            <h2>Client check</h2>
            <button type="button" className={styles.button} aria-expanded={checkOpen} onClick={() => { setCheckOpen(!checkOpen); setFeedback(""); }}>
              {checkOpen ? "Hide checks" : "Review checks"}
            </button>
          </div>
          {checkOpen ? <ClientCheck key={folder.revision} folder={folder} transport={transport} reload={reload} feedback={feedback} setFeedback={setFeedback} /> : (
            <p className={styles.muted}>{folder.confirmed.length} of 5 confirmed</p>
          )}
        </section>
        <Report report={folder.report} />
        <Profile profile={folder.checks.profile} />
      </div>
      <Chat key={folder.report.end} folder={folder} cap={cap} transport={transport} reload={reload} refreshIndex={refreshIndex} />
    </div>
  );
}

function Report({ report }: { report: WorkspaceReport }) {
  return (
    <section className={styles.panel}>
      <h2>Performance report</h2>
      <p className={`${styles.muted} ${styles.subhead}`}>
        {formatWorkspaceDate(report.start)} – {formatWorkspaceDate(report.end)}<br />
        Previous period {formatWorkspaceDate(report.previous_start)} – {formatWorkspaceDate(report.previous_end)}
      </p>
      <dl className={styles.metrics}>
        {metrics.map(([key, title]) => {
          const metric = report.metrics[key];
          const suffix = key === "lead_rate" ? "%" : "";
          return (
            <div key={key}>
              <dt>{title}</dt>
              <dd className={metric.value === null ? styles.unverified : undefined}>
                {metric.value === null ? "Not verified" : number.format(metric.value) + suffix}
              </dd>
              <small className={styles.muted}>
                {metric.source} · Previous {metric.previous === null ? "not verified" : number.format(metric.previous) + suffix}
                {metric.reason ? ` · ${metric.reason}` : ""}
                {metric.previous_reason && metric.previous_reason !== metric.reason ? ` · Previous period: ${metric.previous_reason}` : ""}
              </small>
            </div>
          );
        })}
      </dl>
    </section>
  );
}

function Profile({ profile }: { profile: WorkspaceFolder["checks"]["profile"] }) {
  const fields = [
    ["Goal", profile.goal],
    ["Customer", profile.customer],
    ["Voice", profile.voice],
    ["Competitors", profile.competitors.join(", ")],
  ];
  return (
    <section className={styles.panel}>
      <h2>Client profile</h2>
      <dl className={styles.profile}>
        {fields.map(([label, value]) => (
          <div key={label}><dt>{label}</dt><dd>{value || "Not on file"}</dd></div>
        ))}
      </dl>
    </section>
  );
}

function VerificationComparison({ report }: { report: WorkspaceReport }) {
  return (
    <div className={styles.comparison}>
      <h3>Unconfirmed values for source comparison</h3>
      <p className={styles.muted}>
        {formatWorkspaceDate(report.start)} – {formatWorkspaceDate(report.end)}. Previous period {formatWorkspaceDate(report.previous_start)} – {formatWorkspaceDate(report.previous_end)}. Compare these stored values with Search Console or GA4 for the same dates before confirming.
      </p>
      <dl className={styles.metrics}>
        {metrics.map(([key, title]) => {
          const metric = report.metrics[key];
          return (
            <div key={key}>
              <dt>{title}</dt>
              <dd className={metric.value === null ? styles.unverified : undefined}>
                {metric.value === null ? "Unavailable" : number.format(metric.value) + (key === "lead_rate" ? "%" : "")}
              </dd>
              <small className={styles.muted}>Previous {metric.previous === null ? "unavailable" : number.format(metric.previous) + (key === "lead_rate" ? "%" : "")} · {metric.source}{metric.reason ? ` · ${metric.reason}` : ""}</small>
            </div>
          );
        })}
      </dl>
    </div>
  );
}

function ClientCheck({ folder, transport, reload, feedback, setFeedback }: {
  folder: WorkspaceFolder;
  transport: WorkspaceTransport;
  reload: () => Promise<void>;
  feedback: string;
  setFeedback: (value: string) => void;
}) {
  const [confirmed, setConfirmed] = useState(folder.confirmed);
  const [eventsText, setEventsText] = useState(folder.checks.events.join("\n"));
  const [preview, setPreview] = useState<RepullPreview | null>(null);
  const [editingEvents, setEditingEvents] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const settings = `/${encodeURIComponent(folder.client.slug)}/settings`;
  const checks: [CheckKey, string, string | null, string | undefined, string][] = [
    ["google", "Search Console listing", folder.checks.google, `${settings}/connections`, "I compared the selected listing and totals directly with Search Console."],
    ["ga4", "GA4 property", folder.checks.ga4, `${settings}/connections`, "I checked the property and reporting timezone."],
    ["events", "Lead events", folder.checks.events.join(", ") || null, undefined, "I verified these lead events and the number of visits with a lead against GA4."],
    ["crawl", "Completed crawl", folder.checks.crawl, `/${encodeURIComponent(folder.client.slug)}/site-health`, "I checked the crawl status and date."],
    ["profile", "Client profile", [folder.checks.profile.goal, folder.checks.profile.customer, folder.checks.profile.voice, ...folder.checks.profile.competitors].filter(Boolean).join(" · ") || null, settings, "I reviewed the information on file."],
  ];

  async function action(run: () => Promise<void>) {
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      await run();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <p className={`${styles.muted} ${styles.subhead}`}>Review what’s on file. You can leave an item unchecked and keep working.</p>
      <VerificationComparison report={folder.comparison} />
      <div className={styles.checks}>
        {checks.map(([key, label, evidence, link, confirmation]) => (
          <div className={styles.check} key={key}>
            <h3>{label}</h3>
            <p className={styles.evidence}>{evidence || "Not on file"}</p>
            <label className={styles.muted}>
              <input
                type="checkbox"
                disabled={!evidence || busy || (key === "events" && editingEvents)}
                checked={confirmed.includes(key)}
                onChange={(event) => setConfirmed(event.target.checked ? [...confirmed, key] : confirmed.filter((item) => item !== key))}
              />
              {confirmation}
            </label>
            {link && <a className={styles.link} href={link}>{key === "crawl" ? "View site health" : "Open settings"}</a>}
            {key === "events" && <button className={styles.link} type="button" disabled={busy} onClick={() => { setEditingEvents(!editingEvents); setPreview(null); }}> {editingEvents ? "Close event editor" : "Change lead events"}</button>}
            {key === "events" && editingEvents && (
              <div className={styles.eventsEditor}>
                <label className={styles.label} htmlFor="workspace-lead-events">One exact GA4 event name per line
                  <textarea id="workspace-lead-events" className={styles.textField} rows={3} value={eventsText} disabled={busy} onChange={(event) => { setEventsText(event.target.value); setPreview(null); }} />
                </label>
                {!preview && <button type="button" className={styles.button} disabled={busy || !eventsText.trim()} onClick={() => void action(async () => {
                  const events = eventsText.split("\n").map((entry) => entry.trim()).filter(Boolean);
                  setPreview(await transport<RepullPreview>({ client: folder.client.id, action: "preview" }, { body: { events } }));
                })}>Review event change</button>}
                {preview && (
                  <div className={styles.confirmPanel}>
                    <h3>{preview.needs_approval ? "Approve GA4 history re-pull" : "Review lead events"}</h3>
                    <p className={styles.muted}>{preview.events.join(", ")}</p>
                    <p className={styles.muted}>
                      {preview.start && preview.end ? `${formatWorkspaceDate(preview.start)} – ${formatWorkspaceDate(preview.end)}` : preview.needs_approval ? "The date range is unavailable." : "No historical re-pull is needed."}
                    </p>
                    {preview.reason && <p className={styles.error} role="alert">{preview.reason}</p>}
                    {preview.needs_approval && <p className={styles.muted}>Leads and lead rate stay unverified until the re-pull finishes and the counts match GA4.</p>}
                    <div className={styles.formRow}>
                      <button type="button" className={`${styles.button} ${styles.primary}`} disabled={busy || !!preview.reason || (preview.needs_approval && (!preview.start || !preview.end))} onClick={() => void action(async () => {
                        await transport({ client: folder.client.id, action: "confirm" }, { body: { events: preview.events, token: preview.token } });
                        await reload();
                        setEditingEvents(false);
                        setPreview(null);
                        setFeedback("Lead events updated. Review verification before using the lead figures.");
                      })}>{preview.needs_approval ? "Approve re-pull" : "Save lead events"}</button>
                      <button type="button" className={styles.button} disabled={busy} onClick={() => { setPreview(null); setEditingEvents(false); }}>Cancel</button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
      {error && <p className={styles.error} role="alert">{error}</p>}
      {feedback && <p className={styles.muted} role="status">{feedback}</p>}
      <button className={`${styles.button} ${styles.primary}`} type="button" disabled={busy || editingEvents || confirmed.length === folder.confirmed.length && confirmed.every((key) => folder.confirmed.includes(key))} onClick={() => void action(async () => {
        await transport({ client: folder.client.id, action: "check" }, { body: { confirmed, revision: folder.revision, as_of: folder.report.end } });
        await reload();
        setFeedback("Checks saved.");
      })}>Save checks</button>
    </div>
  );
}

function Chat({ folder, cap, transport, reload, refreshIndex }: {
  folder: WorkspaceFolder;
  cap: number;
  transport: WorkspaceTransport;
  reload: () => Promise<void>;
  refreshIndex: () => Promise<void>;
}) {
  const [question, setQuestion] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [latest, setLatest] = useState<{ question: string; answer: string } | null>(null);
  const [error, setError] = useState("");
  const history = useRef<HTMLDivElement>(null);
  const limitReached = folder.used_usd >= cap;

  useEffect(() => {
    if (history.current) history.current.scrollTop = history.current.scrollHeight;
  }, [folder.history.length, pending, latest]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const draft = question.trim();
    if (draft.length < 3 || pending) return;
    setPending(draft);
    setError("");
    setQuestion("");
    try {
      const result = await transport<{ answer: string }>({ client: folder.client.id, action: "chat" }, {
        body: { question: draft, as_of: folder.report.end },
      });
      setLatest({ question: draft, answer: result.answer });
    } catch (err) {
      setQuestion(draft);
      setError(errorText(err));
    } finally {
      setPending(null);
      await Promise.allSettled([reload(), refreshIndex()]);
    }
  }

  const entries = latest && !folder.history.some((turn) => turn.question === latest.question && turn.answer === latest.answer)
    ? [...folder.history, latest] : folder.history;

  return (
    <section className={`${styles.panel} ${styles.chat}`} aria-label={`Chat about ${folder.client.name}`}>
      <div className={styles.chatHeader}>
        <h2>Ask Organic IQ</h2>
        <p className={styles.muted}>{money.format(folder.used_usd)} used · {money.format(Math.max(0, cap - folder.used_usd))} left</p>
      </div>
      {entries.length || pending ? (
        <div className={styles.history} ref={history} aria-live="polite">
          {entries.map((turn, index) => (
            <div className={styles.turn} key={index}>
              <p className={styles.question}>{turn.question}</p>
              <p className={styles.answer}>{turn.answer}</p>
            </div>
          ))}
          {pending && <div className={styles.turn}><p className={styles.question}>{pending}</p><p className={styles.muted} role="status">Reading the report…</p></div>}
        </div>
      ) : <p className={styles.muted}>Ask about this client’s report. The answer uses the same dates and verified numbers.</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
      {limitReached && <p className={styles.muted}>Monthly limit reached. Stored answers are still available.</p>}
      <form onSubmit={(event) => void send(event)}>
        <label className={styles.label} htmlFor="workspace-question">Question about {folder.client.name}
          <textarea id="workspace-question" className={styles.textField} value={question} maxLength={1500} onChange={(event) => setQuestion(event.target.value)} placeholder="How many visits became leads?" />
        </label>
        <button type="submit" className={`${styles.button} ${styles.primary}`} disabled={question.trim().length < 3 || !!pending}>Ask</button>
      </form>
    </section>
  );
}
