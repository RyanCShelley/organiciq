"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";
import Link from "next/link";
import { useParams, usePathname, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, useTransition } from "react";

import {
  checkLiveAction,
  markPartAction,
  moveTaskAction,
  sendTaskAction,
  taskTextAction,
  updateTaskAction,
  workAction,
} from "@/app/(app)/[clientSlug]/engine/actions";
import {
  DARK,
  Pill,
  RejectForm,
  StyleNotesBanner,
  TEAL,
  formatDay,
  shortPage,
  toneStyle,
  type Tone,
} from "@/components/engine-workbench/tokens";
import { Spinner } from "@/components/ui/Spinner";
import {
  REJECTION_REASONS,
  WORK_ROLES, WORK_PRIORITIES, type WorkRole, type WorkPriority,
  type Allowance,
  type EngineTask,
  type MonthWork,
  type RejectionReason,
  type TaskPart,
  type TaskPartInput,
  type TaskPlan,
  type WorkTool,
} from "@/lib/engine";
import { monthLabel, shiftMonth } from "@/lib/focus";

const STATUS_TONE: Record<string, Tone> = {
  confirmed: "info",
  sent: "ok",
  shipped: "lime",
  rejected: "miss",
  dropped: "warn",
};

type EditableSection = {
  uid: string;
  id: string;
  name: string;
  status: "open" | "done";
  custom: boolean;
  stepsText: string;
};

function parseGrowthSections(task: EngineTask): EditableSection[] {
  const parts = task.parts ?? [];
  const rawSections: { name: string; lines: string[] }[] = [];
  for (const step of task.steps ?? []) {
    if (step.startsWith("# ")) {
      rawSections.push({ name: step.slice(2).replace(/^\d+\.\s*/, "").trim(), lines: [] });
    } else if (rawSections.length > 0) {
      rawSections[rawSections.length - 1].lines.push(step);
    } else {
      rawSections.push({ name: parts[0]?.name ?? "Task steps", lines: [step] });
    }
  }

  if (parts.length > 0) {
    return parts.map((p, idx) => {
      const matched =
        rawSections[idx] ??
        rawSections.find((s) => s.name.toLowerCase() === p.name.trim().toLowerCase());
      return {
        uid: `${p.id || "part"}-${idx}`,
        id: p.id || (p.custom ? "CUSTOM" : ""),
        name: p.name,
        status: p.status ?? "open",
        custom: Boolean(p.custom || p.id === "CUSTOM"),
        stepsText: matched ? matched.lines.join("\n") : "",
      };
    });
  }

  return rawSections.map((s, idx) => ({
    uid: `sec-${idx}`,
    id: "",
    name: s.name,
    status: "open",
    custom: false,
    stepsText: s.lines.join("\n"),
  }));
}

/** A growth action's steps come under "# " headings (its parts); any other task's steps are a plain list. */
function Steps({ steps, grouped }: { steps: string[]; grouped: boolean }) {
  if (!grouped) {
    return (
      <div className="space-y-2">
        {steps.map((step, i) => (
          <div key={i} className="flex items-start gap-2.5 text-[13px] text-[#171a22]">
            <span className="mt-0.5 flex h-5 w-5 flex-none items-center justify-center rounded-full bg-[#223540] text-[11px] font-bold text-white">
              {i + 1}
            </span>
            <span>{step}</span>
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className="space-y-2.5">
      {steps.map((step, i) =>
        step.startsWith("# ") ? (
          <div key={i} className="pt-1 font-[var(--font-heading)] text-[13px] font-bold text-[#0a0c0f]">
            {step.slice(2)}
          </div>
        ) : (
          <div key={i} className="flex gap-2 pl-2 text-[13px] text-[#171a22]">
            <span aria-hidden className="text-[#00a99d]">→</span>
            <span>{step}</span>
          </div>
        ),
      )}
    </div>
  );
}

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">{label}</div>
      <div className="mt-1">{children}</div>
    </div>
  );
}

/** Where a part opens its tool: on the page itself, or on the topic for a new page. */
function toolHref(slug: string, part: TaskPart, task: EngineTask): string | null {
  if (!part.tool_path || !part.tool_param) return null;
  const value = part.tool_param === "term" ? task.search : task.page;
  return `/${slug}${part.tool_path}?${part.tool_param}=${encodeURIComponent(value)}${part.tool_kind ? `&kind=${part.tool_kind}` : ""}&from=plan`;
}

/** Each part of the action and the tool that carries it out; a part no tool covers is a plain step. */
function Parts({ task, clientId, onChange }: { task: EngineTask; clientId: string; onChange: (t: EngineTask) => void }) {
  const { clientSlug } = useParams<{ clientSlug: string }>();
  const [pending, start] = useTransition();
  const [error, setError] = useState<string | null>(null);
  const mark = (index: number, done: boolean) =>
    start(async () => {
      const r = await markPartAction(clientId, task.id, index, done);
      if (r.ok) {
        setError(null);
        onChange(r.value);
      } else setError(r.error);
    });
  const [message, setMessage] = useState<string | null>(null);
  const check = () =>
    start(async () => {
      const r = await checkLiveAction(clientId, task.id);
      if (!r.ok) {
        setError(r.error);
        return;
      }
      setError(null);
      onChange(r.value.task);
      const c = r.value.check;
      const tw =
        c.teamwork && c.teamwork.marked
          ? `${c.teamwork.marked} part${c.teamwork.marked === 1 ? "" : "s"} marked done from Teamwork. `
          : c.teamwork?.error
            ? `Teamwork: ${c.teamwork.error} `
            : "";
      setMessage(
        tw +
          (c.unreadable
            ? `Could not read the page, so nothing was judged: ${c.unreadable}`
            : c.live
              ? `${c.live} part${c.live === 1 ? "" : "s"} seen live and marked done.`
              : "Nothing new is live on the page yet."),
      );
    });
  const parts = task.parts ?? [];
  if (task.rule_id.startsWith("SH-")) return (
    <Detail label="Verify before shipping">
      <Link className="font-semibold text-[#00665f] underline" href={`/${clientSlug}/site-health`}>Run a new Site Health crawl</Link>
      {" "}and confirm the affected URL was checked and the issue is resolved.
    </Detail>
  );
  if (parts.length === 0) return null;
  return (
    <Detail label="Do it in">
      <ul className="divide-y divide-[#f1f2f3] rounded-xl border border-[#ececec] bg-white">
        {parts.map((part, i) => {
          const href = toolHref(clientSlug, part, task);
          const isMc1 = part.id === "MC-1";
          const isCustom = Boolean(part.custom || part.id === "CUSTOM");
          const verb = isMc1 ? "Rewrite title & meta" : part.tool_verb;
          return (
            <li key={`${part.id}-${i}`} className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-semibold text-[#0a0c0f]">
                  {i + 1}. {part.name}
                </span>
                {isCustom ? <Pill t="ok">Custom</Pill> : null}
                {isMc1 ? <Pill t="lime">Title &amp; Meta</Pill> : null}
                {part.status === "done" ? (
                  <Pill t="ok">
                    ✓ Done{part.done_at ? ` ${part.done_at.slice(0, 10)}` : ""}
                    {part.done_by ? ` by ${part.done_by}` : ""}
                  </Pill>
                ) : null}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {href ? (
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="text-xs text-[#7a838c]">{part.tool_label}</span>
                    <Link
                      href={href}
                      className="rounded-full border border-[#e3e6e8] bg-white px-3 py-1 text-xs font-semibold text-[#00857b] hover:bg-[#eef8f7]"
                    >
                      {verb}
                    </Link>
                  </span>
                ) : (
                  <span className="text-xs text-[#7a838c]">
                    {isCustom ? "Custom step" : "Step to do by hand"}
                  </span>
                )}

                {part.status === "done" ? (
                  <button
                    type="button"
                    disabled={pending}
                    onClick={() => mark(i, false)}
                    className="cursor-pointer text-xs font-semibold text-[#4a5560] underline disabled:opacity-50"
                  >
                    Not done
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={pending}
                    onClick={() => mark(i, true)}
                    className="cursor-pointer rounded-full bg-[#223540] px-3 py-1 text-xs font-semibold text-white disabled:opacity-50"
                  >
                    Mark done
                  </button>
                )}
              </div>

              {part.verified_how ? (
                <details className="basis-full text-xs text-[#00665f]">
                  <summary className="cursor-pointer font-semibold">✓ Seen live on the page</summary>
                  <p className="mt-1 text-[#4a5560]">{part.verified_how}</p>
                </details>
              ) : part.status === "done" && part.done_how ? (
                <p className="basis-full text-xs text-[#4a5560]">
                  {part.done_how}{" "}
                  {part.last_check?.result === "unreadable"
                    ? "The page could not be read to confirm it."
                    : part.last_check?.result === "not_live"
                      ? "Not seen live on the page yet."
                      : part.last_check?.result === "cannot"
                        ? ""
                        : "The page has not been checked yet."}
                </p>
              ) : part.status !== "done" && part.last_check ? (
                <p
                  className={`basis-full text-xs ${
                    part.last_check.result === "unreadable" ? "text-amber-800" : "text-[#4a5560]"
                  }`}
                >
                  {part.last_check.result === "not_live" ? "Not live yet. " : ""}
                  {part.last_check.note}
                </p>
              ) : null}
            </li>
          );
        })}
      </ul>
      {error ? (
        <p role="alert" className="mt-2 text-xs text-red-800">
          {error}
        </p>
      ) : null}
      <div className="mt-2.5 flex flex-wrap items-center gap-3">
        <button
          type="button"
          disabled={pending}
          onClick={check}
          className="cursor-pointer rounded-full border border-[#e3e6e8] bg-white px-3.5 py-1 text-xs font-semibold text-[#223540] hover:bg-[#f6f7f7] disabled:opacity-50"
        >
          {pending ? (
            <>
              <Spinner />
              Reading the page…
            </>
          ) : (
            "Check Teamwork and the page"
          )}
        </button>
        {message ? <span className="text-xs text-[#4a5560]">{message}</span> : null}
      </div>
      <p className="mt-2 text-xs text-[#7a838c]">
        Marking a part done adds it to{" "}
        <Link href={`/${clientSlug}/annotations`} className="font-semibold text-[#00857b] hover:underline">
          Annotations
        </Link>{" "}
        and starts measuring it. The page is also read once a day: when it shows a part&apos;s change, that part is marked done for you.
      </p>
    </Detail>
  );
}

/** What was confirmed, in full: the same words that go to Teamwork, readable here at any time, before or after it is sent. */
function TaskDetails({ task, clientId, onChange }: { task: EngineTask; clientId: string; onChange: (t: EngineTask) => void }) {
  const [editing, setEditing] = useState(false);
  const [sections, setSections] = useState<EditableSection[]>(() => parseGrowthSections(task));
  const [flatText, setFlatText] = useState(() => (task.steps ?? []).join("\n"));
  const [newCustomName, setNewCustomName] = useState("");
  const [newCustomBody, setNewCustomBody] = useState("");
  const [saving, startSave] = useTransition();
  const [saveError, setSaveError] = useState<string | null>(null);

  const canEdit = task.status !== "shipped" && task.status !== "dropped" && task.status !== "rejected";
  const isGrowth = task.kind === "growth_action";

  function openEditor() {
    setSections(parseGrowthSections(task));
    setFlatText((task.steps ?? []).join("\n"));
    setNewCustomName("");
    setNewCustomBody("");
    setSaveError(null);
    setEditing(true);
  }

  function addCustomSection() {
    const title = newCustomName.trim();
    if (!title) return;
    const lines = newCustomBody
      .split("\n")
      .map((l) => l.trim())
      .filter(Boolean);
    const bodyText = lines.length > 0 ? lines.join("\n") : title;
    setSections((prev) => [
      ...prev,
      {
        uid: `custom-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        id: "CUSTOM",
        name: title,
        status: "open",
        custom: true,
        stepsText: bodyText,
      },
    ]);
    setNewCustomName("");
    setNewCustomBody("");
  }

  function saveSteps() {
    setSaveError(null);
    startSave(async () => {
      if (isGrowth) {
        const steps: string[] = [];
        const parts: TaskPartInput[] = [];
        sections.forEach((sec, idx) => {
          steps.push(`# ${idx + 1}. ${sec.name}`);
          steps.push(
            ...sec.stepsText
              .split("\n")
              .map((l) => l.trim())
              .filter(Boolean),
          );
          parts.push({
            id: sec.custom ? "CUSTOM" : sec.id,
            name: sec.name,
            status: sec.status,
            ...(sec.custom ? { custom: true } : {}),
          });
        });
        const r = await updateTaskAction(clientId, task.id, { steps, parts });
        if (r.ok) {
          onChange(r.value);
          setEditing(false);
        } else {
          setSaveError(r.error);
        }
      } else {
        const steps = flatText
          .split("\n")
          .map((l) => l.trim())
          .filter(Boolean);
        const r = await updateTaskAction(clientId, task.id, { steps });
        if (r.ok) {
          onChange(r.value);
          setEditing(false);
        } else {
          setSaveError(r.error);
        }
      }
    });
  }

  const measured = [task.metric ? `Measured on ${task.metric}` : null, task.check_on ? `checked ${task.check_on}` : null]
    .filter(Boolean)
    .join(", ");

  return (
    <div className="mt-3 space-y-4 rounded-xl border border-[#ececec] bg-[#f6f7f7] p-4 text-sm text-[#4a5560]">
      <Detail label="Page">
        <a href={task.page} target="_blank" rel="noreferrer" className="break-all font-medium text-[#00857b] hover:underline">
          {task.page}
        </a>
      </Detail>
      {task.why ? <Detail label="Why this page">{task.why}</Detail> : null}
      {isGrowth || task.rule_id.startsWith("SH-") ? <Parts task={task} clientId={clientId} onChange={onChange} /> : null}

      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
            {isGrowth ? "The parts, and what to do in each" : "Steps"}
          </span>
          {canEdit ? (
            <button
              type="button"
              onClick={() => (editing ? setEditing(false) : openEditor())}
              className="cursor-pointer rounded-full border border-[#d3d7d9] bg-white px-3 py-1 text-xs font-semibold text-[#223540] hover:bg-[#eef8f7]"
            >
              {editing ? "Cancel editing" : "Edit steps & custom steps"}
            </button>
          ) : null}
        </div>

        <div className="mt-2">
          {editing ? (
            <div className="space-y-3 rounded-xl border border-[#ececec] bg-white p-3.5">
              {isGrowth ? (
                <>
                  {sections.map((sec, idx) => (
                    <div key={sec.uid} className="rounded-[10px] border border-[#f1f2f3] bg-[#f8f8f8] p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5">
                          <span className="text-xs font-bold text-[#0a0c0f]">
                            {idx + 1}. {sec.name}
                          </span>
                          {sec.custom ? <Pill t="ok">Custom</Pill> : null}
                        </div>
                        {sec.custom ? (
                          <button
                            type="button"
                            onClick={() => setSections((prev) => prev.filter((s) => s.uid !== sec.uid))}
                            className="cursor-pointer text-xs font-semibold text-[oklch(0.48_0.17_25)] hover:underline"
                          >
                            Remove custom step
                          </button>
                        ) : null}
                      </div>
                      <textarea
                        value={sec.stepsText}
                        onChange={(e) =>
                          setSections((prev) =>
                            prev.map((s) => (s.uid === sec.uid ? { ...s, stepsText: e.target.value } : s)),
                          )
                        }
                        rows={Math.min(8, Math.max(2, sec.stepsText.split("\n").length + 1))}
                        aria-label={`Steps for ${sec.name}`}
                        className="mt-2 w-full rounded-[10px] border border-[#e3e6e8] bg-white px-3 py-2 text-[13px] text-[#171a22] focus:border-[#00a99d] focus:outline-none"
                      />
                    </div>
                  ))}

                  <div className="rounded-[10px] border border-dashed border-[#d3d7d9] bg-white p-3">
                    <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
                      Add custom step
                    </div>
                    <div className="mt-2 space-y-2">
                      <input
                        type="text"
                        value={newCustomName}
                        onChange={(e) => setNewCustomName(e.target.value)}
                        placeholder="Custom step title"
                        aria-label="Custom step title"
                        className="w-full rounded-[10px] border border-[#e3e6e8] bg-white px-3 py-1.5 text-[13px] text-[#171a22] placeholder:text-[#7a838c] focus:border-[#00a99d] focus:outline-none"
                      />
                      <textarea
                        value={newCustomBody}
                        onChange={(e) => setNewCustomBody(e.target.value)}
                        rows={2}
                        placeholder="Instructions (one per line, optional)"
                        aria-label="Custom step instructions"
                        className="w-full rounded-[10px] border border-[#e3e6e8] bg-white px-3 py-1.5 text-[13px] text-[#171a22] placeholder:text-[#7a838c] focus:border-[#00a99d] focus:outline-none"
                      />
                      <button
                        type="button"
                        disabled={!newCustomName.trim()}
                        onClick={addCustomSection}
                        className="cursor-pointer rounded-full border border-[#223540] bg-white px-3.5 py-1 text-xs font-semibold text-[#223540] hover:bg-[#eef8f7] disabled:opacity-45"
                      >
                        + Add to task
                      </button>
                    </div>
                  </div>
                </>
              ) : (
                <div className="space-y-1.5">
                  <div className="text-xs text-[#7a838c]">One step per line — edit, reorder, or add custom steps below.</div>
                  <textarea
                    value={flatText}
                    onChange={(e) => setFlatText(e.target.value)}
                    rows={Math.min(12, Math.max(4, flatText.split("\n").length + 1))}
                    aria-label="Task steps"
                    className="w-full rounded-[10px] border border-[#e3e6e8] bg-white px-3 py-2 text-[13px] text-[#171a22] focus:border-[#00a99d] focus:outline-none"
                  />
                </div>
              )}

              {saveError ? (
                <p role="alert" className="text-xs text-red-800">
                  {saveError}
                </p>
              ) : null}

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={saving}
                  onClick={saveSteps}
                  className="cursor-pointer rounded-full bg-[#223540] px-4 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
                >
                  {saving ? "Saving…" : "Save steps"}
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => setEditing(false)}
                  className="cursor-pointer rounded-full border border-[#e3e6e8] bg-white px-3.5 py-1.5 text-xs font-semibold text-[#4a5560]"
                >
                  Cancel
                </button>
              </div>
            </div>
          ) : task.steps.length > 0 ? (
            <Steps steps={task.steps} grouped={isGrowth} />
          ) : (
            <p className="text-xs text-[#7a838c]">No steps recorded yet.</p>
          )}
        </div>
      </div>

      {task.done_when ? <Detail label="Done when">{task.done_when}</Detail> : null}
      {measured || task.effort_min ? (
        <Detail label="Measured and sized">
          {[measured, task.effort_min ? `Estimated ${task.effort_min} minutes` : null].filter(Boolean).join(" · ")}
        </Detail>
      ) : null}
      {task.evidence.length > 0 ? (
        <Detail label="Evidence and limitations">
          <ul className="list-disc space-y-1 pl-5 text-[13px]">
            {task.evidence.map((e, i) => (
              <li key={i}>{e}</li>
            ))}
          </ul>
        </Detail>
      ) : null}
      <Detail label="Where it stands">
        Confirmed by {task.confirmed_by}
        {task.teamwork_removed ? (
          " · removed from Teamwork"
        ) : task.teamwork_task_url ? (
          <>
            {" · "}
            <a href={task.teamwork_task_url} target="_blank" rel="noreferrer" className="text-[#00857b] hover:underline">
              In Teamwork
            </a>
            {task.teamwork_subtasks ? ` with ${task.teamwork_subtasks} subtask${task.teamwork_subtasks === 1 ? "" : "s"}` : ""}
            {task.teamwork_subtasks_missing ? ` (${task.teamwork_subtasks_missing} removed there)` : ""}
          </>
        ) : (
          " · not sent to Teamwork yet"
        )}
        {task.shipped_at ? ` · shipped ${task.shipped_at.slice(0, 10)}` : ""}
      </Detail>
    </div>
  );
}

type Progress = { state: "done" | "partly" | "not_started"; done: number; total: number };

/** How far an approved action got: shipped (or every part done), some parts done, or nothing done. */
function progressOf(task: EngineTask): Progress {
  const parts = task.parts ?? [];
  const done = parts.filter((p) => p.status === "done").length;
  if (task.status === "shipped" || (parts.length > 0 && done === parts.length)) return { state: "done", done, total: parts.length };
  return { state: done > 0 ? "partly" : "not_started", done, total: parts.length };
}

function ProgressPill({ task }: { task: EngineTask }) {
  const p = progressOf(task);
  if (p.state === "done") return <Pill t="lime">Done</Pill>;
  if (p.state === "partly") return <Pill t="warn">Partly done · {p.done} of {p.total} parts</Pill>;
  return <Pill t="miss">Not started</Pill>;
}

/** The last time the live page was read and showed none of the action's changes, for an action nothing is marked done on. */
function noChangeSeen(task: EngineTask): string | null {
  if (progressOf(task).state !== "not_started") return null;
  const reads = (task.parts ?? []).map((p) => p.last_check).filter((c) => c?.result === "not_live").map((c) => c!.at).sort();
  const last = reads[reads.length - 1];
  return last ? `Page last read ${formatDay(last)}: no change seen.` : null;
}

/** A link to the same screen with another month's plan showing (null = the current month). */
function usePlanHref() {
  const pathname = usePathname();
  const params = useSearchParams();
  return (month: string | null) => {
    const query = new URLSearchParams(params.toString());
    if (month) query.set("plan", month);
    else query.delete("plan");
    const text = query.toString();
    return `${pathname}${text ? `?${text}` : ""}#plan`;
  };
}

function TaskRow({
  clientId,
  task,
  team,
  teamwork,
  rejectionReasons,
  onChange,
  moveTo = null,
}: {
  clientId: string;
  task: EngineTask;
  team: { email: string; name: string | null }[];
  teamwork: TaskPlan["teamwork"];
  rejectionReasons: RejectionReason[];
  onChange: (task: EngineTask) => void;
  /** Set on an earlier month's plan: the current month, which unfinished work can be moved to. */
  moveTo?: string | null;
}) {
  const [pending, startTransition] = useTransition();
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [open, setOpen] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);
  const health = task.rule_id.startsWith("SH-");
  const routed = Boolean(task.teamwork_task_id && !task.teamwork_removed);

  function run(task_: () => Promise<{ ok: true; value: EngineTask } | { ok: false; error: string }>) {
    setError(null);
    startTransition(async () => {
      const result = await task_();
      if (result.ok) {
        onChange(result.value);
        setRejectOpen(false);
      } else setError(result.error);
    });
  }

  return (
    <li className="py-3.5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5 font-semibold text-[#0a0c0f]">
            <button
              type="button"
              onClick={() => setOpen((o) => !o)}
              aria-expanded={open}
              aria-label={`${open ? "Hide" : "Show"} the details of ${task.title}`}
              className="mr-0.5 inline-flex cursor-pointer align-middle text-[#4a5560] hover:text-[#0a0c0f]"
            >
              <ChevronRight size={16} aria-hidden className={`transition-transform ${open ? "rotate-90" : ""}`} />
            </button>
            <button type="button" onClick={() => setOpen((o) => !o)} className="cursor-pointer text-left hover:underline">
              {task.title}
            </button>
            {task.kind === "growth_action" ? (
              <Pill t="lime">growth action</Pill>
            ) : task.kind === "suggestion" ? (
              <Pill t="warn">confirmed by {task.confirmed_by.split("@")[0]}</Pill>
            ) : null}
          </div>
          <div className="mt-0.5 truncate pl-5 text-xs text-[#4a5560]" title={task.page}>
            {health ? "Site Health" : `“${task.search}”`} · {shortPage(task.page)}
            {task.moved_from ? ` · moved from ${monthLabel(task.moved_from)}` : ""}
          </div>
          {task.status === "shipped" && task.check_on ? (
            <div className="mt-0.5 pl-5 text-xs text-[#7a838c]">
              Shipped; its result shows on the monthly review from{" "}
              {new Date(`${task.check_on}T00:00:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" })}.
            </div>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-1.5">
          {moveTo && task.status !== "shipped" ? <ProgressPill task={task} /> : null}
          <Pill t={STATUS_TONE[task.status] ?? "info"}>{task.status}</Pill>
        </div>
      </div>

      <div className="mt-2.5 flex flex-wrap items-center gap-2 pl-5 text-xs">
        {health || task.owner_role || task.priority || open ? (
          <>
            <select aria-label="Responsible team" value={task.owner_role ?? ""}
              className="rounded-[10px] border border-[#e3e6e8] bg-white px-2.5 py-1 text-[#171a22]"
              disabled={pending || routed || task.status === "shipped"}
              onChange={e => { const owner_role = e.target.value as WorkRole;
                run(() => updateTaskAction(clientId, task.id, { owner_role })); }}>
              <option disabled value="">Choose team</option>
              {WORK_ROLES.map(role => <option key={role}>{role}</option>)}
            </select>
            <select aria-label="Priority" value={task.priority ?? ""}
              className="rounded-[10px] border border-[#e3e6e8] bg-white px-2.5 py-1 text-[#171a22]"
              disabled={pending || routed || task.status === "shipped"}
              onChange={e => { const priority = e.target.value as WorkPriority;
                run(() => updateTaskAction(clientId, task.id, { priority })); }}>
              <option disabled value="">Priority</option>
              {WORK_PRIORITIES.map(p => <option key={p} value={p}>{p} priority</option>)}
            </select>
          </>
        ) : null}
        {team.length > 0 ? (
          <select
            value={task.assignee_email ?? ""}
            disabled={pending || task.status === "shipped"}
            onChange={(e) =>
              run(() =>
                updateTaskAction(clientId, task.id, e.target.value ? { assignee_email: e.target.value } : { clear_assignee: true }),
              )
            }
            aria-label="Assignee"
            className="rounded-[10px] border border-[#e3e6e8] bg-white px-2.5 py-1 text-[#171a22]"
          >
            <option value="">Unassigned</option>
            {team.map((m) => (
              <option key={m.email} value={m.email}>
                {m.name || m.email}
              </option>
            ))}
          </select>
        ) : null}
        <input
          type="date"
          value={task.due ?? ""}
          disabled={pending || task.status === "shipped"}
          onChange={(e) => run(() => updateTaskAction(clientId, task.id, e.target.value ? { due: e.target.value } : { clear_due: true }))}
          aria-label="Due date"
          className="rounded-[10px] border border-[#e3e6e8] bg-white px-2.5 py-1 text-[#171a22]"
        />

        {task.teamwork_removed ? (
          <span className="rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 font-semibold text-amber-800">Removed from Teamwork</span>
        ) : task.teamwork_task_url ? (
          <a href={task.teamwork_task_url} target="_blank" rel="noreferrer" className="font-semibold text-[#00857b] hover:underline">
            In Teamwork ↗
          </a>
        ) : null}
        {task.teamwork_task_url && !task.teamwork_removed && !task.teamwork_subtasks_missing ? null : teamwork.configured && (teamwork.tasklist_id || (task.teamwork_task_url && !task.teamwork_removed)) ? (
          <button
            type="button"
            disabled={pending}
            onClick={() => run(() => sendTaskAction(clientId, task.id))}
            className="cursor-pointer rounded-full bg-[#00a99d] px-3.5 py-1 font-semibold text-white hover:bg-[#008077] disabled:opacity-50"
          >
            {pending ? (
              <>
                <Spinner />
                Sending…
              </>
            ) : task.teamwork_removed ? (
              "Send again"
            ) : task.teamwork_subtasks_missing ? (
              `Add back ${task.teamwork_subtasks_missing} subtask${task.teamwork_subtasks_missing === 1 ? "" : "s"}`
            ) : (
              "Send to Teamwork"
            )}
          </button>
        ) : (
          <span className="text-[#7a838c]">
            {teamwork.configured ? "No Teamwork tasklist for this client" : "Teamwork not set up here"}
          </span>
        )}

        <button
          type="button"
          onClick={async () => {
            const result = await taskTextAction(clientId, task.id);
            if (result.ok) {
              await navigator.clipboard.writeText(result.value);
              setCopied(true);
              setTimeout(() => setCopied(false), 1500);
            } else setError(result.error);
          }}
          className="cursor-pointer font-semibold text-[#4a5560] hover:text-[#0a0c0f] hover:underline"
        >
          {copied ? "Copied ✓" : "Copy as text"}
        </button>

        {task.status !== "shipped" ? (
          <button
            type="button"
            disabled={pending}
            onClick={() => run(() => updateTaskAction(clientId, task.id, { status: "shipped" }))}
            className="cursor-pointer font-semibold text-[#2f5a00] hover:underline disabled:opacity-50"
          >
            {health ? "Verified · mark shipped" : "Mark shipped"}
          </button>
        ) : null}

        {moveTo && task.status !== "shipped" ? (
          <button
            type="button"
            disabled={pending}
            onClick={() => run(() => moveTaskAction(clientId, task.id, moveTo))}
            className="cursor-pointer font-semibold text-[#00857b] hover:underline disabled:opacity-50"
          >
            Move to {monthLabel(moveTo).split(" ")[0]}
          </button>
        ) : null}

        <button
          type="button"
          disabled={pending}
          onClick={() => setRejectOpen((o) => !o)}
          className="cursor-pointer font-semibold text-[oklch(0.48_0.17_25)] hover:underline disabled:opacity-50"
        >
          {rejectOpen ? "Cancel" : "Drop / Reject"}
        </button>
      </div>

      {rejectOpen ? (
        <div className="mt-3 pl-5">
          <RejectForm
            reasons={rejectionReasons}
            busy={pending}
            allowDropWithoutReason
            onCancel={() => setRejectOpen(false)}
            onSubmit={(payload) =>
              run(() =>
                updateTaskAction(clientId, task.id, {
                  status: payload.status,
                  ...(payload.rejection_reason ? { rejection_reason: payload.rejection_reason } : {}),
                  ...(payload.rejection_note ? { rejection_note: payload.rejection_note } : {}),
                }),
              )
            }
          />
        </div>
      ) : null}

      {open ? <TaskDetails task={task} clientId={clientId} onChange={onChange} /> : null}
      {error ? (
        <p role="alert" className="mt-2 rounded-[10px] px-3 py-2 text-xs" style={toneStyle("miss")}>
          {error}
        </p>
      ) : null}
    </li>
  );
}

/** The month's work by the tool that does it: what is open, what is done, and what the page has been seen to show. */
function ByTool({ work, past }: { work: MonthWork; past: boolean }) {
  const { clientSlug } = useParams<{ clientSlug: string }>();
  const href = (t: WorkTool, i: WorkTool["items"][number]) =>
    t.path && t.param
      ? `/${clientSlug}${t.path}?${t.param}=${encodeURIComponent(t.param === "term" ? i.search : i.page)}${i.kind ? `&kind=${i.kind}` : ""}&from=plan`
      : null;
  return (
    <div className="mt-5 border-t border-[#ececec] pt-4">
      <h3 className="font-[var(--font-heading)] text-sm font-bold text-[#0a0c0f]">{past ? `${monthLabel(work.month)}: the work, by tool` : "This month\u2019s work, by tool"}</h3>
      <p className="mt-1 text-xs text-[#4a5560]">
        {work.done} of {work.parts} parts done{work.seen_live ? `, ${work.seen_live} seen live on the page` : ""}. See them measured in{" "}
        <Link href={`/${clientSlug}/annotations`} className="font-semibold text-[#00857b] hover:underline">
          Annotations
        </Link>
        .
      </p>
      <ul className="mt-2 divide-y divide-[#f1f2f3] text-sm">
        {work.by_tool.map((t) => (
          <li key={t.tool} className="py-2">
            <details>
              <summary className="flex cursor-pointer flex-wrap items-baseline justify-between gap-2">
                <span className="font-semibold text-[#0a0c0f]">{t.label}</span>
                <span className="text-xs tabular-nums text-[#7a838c]">
                  {t.open} open · {t.done} done{t.seen_live ? ` · ${t.seen_live} seen live` : ""}
                </span>
              </summary>
              <ul className="mt-2 space-y-1 pl-3 text-xs">
                {t.items.map((i) => {
                  const to = href(t, i);
                  return (
                    <li key={`${i.task_id}-${i.part}`} className="flex flex-wrap items-center justify-between gap-2">
                      <span className={i.done ? "text-[#7a838c] line-through" : "text-[#171a22]"}>
                        {i.name} <span className="text-[#7a838c]">· {shortPage(i.page)}</span>
                        {i.seen_live ? <span className="ml-1 font-semibold text-[#00665f]">✓ seen live</span> : null}
                      </span>
                      {!i.done && to ? (
                        <Link href={to} className="font-semibold text-[#00857b] hover:underline">
                          Open
                        </Link>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </details>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Work approved for an earlier month and never finished, shown on the current plan so it is moved here or dropped, not lost. */
function Leftover({
  clientId,
  initial,
  matches,
  workMonth,
  rejectionReasons,
  onMoved,
}: {
  clientId: string;
  initial: EngineTask[];
  matches: (task: EngineTask) => boolean;
  workMonth: string;
  rejectionReasons: RejectionReason[];
  onMoved: (task: EngineTask) => void;
}) {
  const planHref = usePlanHref();
  const [remaining, setItems] = useState<EngineTask[]>(initial);
  const items = remaining.filter(matches);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [droppingId, setDroppingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (items.length === 0) return null;

  const months = [...new Set(items.map((t) => t.month))];
  const thisMonth = monthLabel(workMonth).split(" ")[0];

  async function settle(task: EngineTask, action: () => Promise<{ ok: true; value: EngineTask } | { ok: false; error: string }>, moved: boolean) {
    setBusyId(task.id);
    setError(null);
    const result = await action();
    setBusyId(null);
    if (!result.ok) return setError(result.error);
    setItems((current) => current.filter((t) => t.id !== task.id));
    setDroppingId(null);
    if (moved) onMoved(result.value);
  }

  return (
    <div className="mt-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3.5">
      <h3 className="font-[var(--font-heading)] text-sm font-bold text-[#0a0c0f]">
        Left over from {months.length === 1 ? monthLabel(months[0]) : "earlier months"} ({items.length})
      </h3>
      <p className="mt-0.5 text-xs text-[#4a5560]">
        Approved before {thisMonth} and not finished. Move each one to {thisMonth}, where it counts toward this month&apos;s growth actions, or drop it.
      </p>
      {error ? (
        <p role="alert" className="mt-2 rounded-[10px] px-3 py-2 text-xs" style={toneStyle("miss")}>
          {error}
        </p>
      ) : null}
      <ul className="mt-2 divide-y divide-amber-200 text-sm">
        {items.map((t) => {
          const note = noChangeSeen(t);
          const busy = busyId === t.id;
          return (
            <li key={t.id} className="py-2.5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5 font-semibold text-[#0a0c0f]">
                    {t.title}
                    <ProgressPill task={t} />
                  </div>
                  <div className="mt-0.5 truncate text-xs text-[#4a5560]" title={t.page}>
                    {t.owner_role ?? t.search} · {shortPage(t.page)} · approved for{" "}
                    <Link href={planHref(t.month)} className="font-semibold text-[#00857b] hover:underline">
                      {monthLabel(t.month)}
                    </Link>
                  </div>
                  {note ? <div className="mt-0.5 text-xs text-[#4a5560]">{note}</div> : null}
                </div>
                <div className="flex flex-wrap items-center gap-3 text-xs">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => settle(t, () => moveTaskAction(clientId, t.id, workMonth), true)}
                    className="cursor-pointer rounded-full bg-[#00a99d] px-3.5 py-1 font-semibold text-white hover:bg-[#008077] disabled:opacity-50"
                  >
                    {busy && droppingId !== t.id ? "Moving…" : `Move to ${thisMonth}`}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => setDroppingId((id) => (id === t.id ? null : t.id))}
                    className="cursor-pointer font-semibold text-[oklch(0.48_0.17_25)] hover:underline disabled:opacity-50"
                  >
                    {droppingId === t.id ? "Cancel" : "Drop"}
                  </button>
                </div>
              </div>
              {droppingId === t.id ? (
                <div className="mt-2.5">
                  <RejectForm
                    reasons={rejectionReasons}
                    busy={busy}
                    allowDropWithoutReason
                    onCancel={() => setDroppingId(null)}
                    onSubmit={(payload) =>
                      settle(
                        t,
                        () =>
                          updateTaskAction(clientId, t.id, {
                            status: payload.status,
                            ...(payload.rejection_reason ? { rejection_reason: payload.rejection_reason } : {}),
                            ...(payload.rejection_note ? { rejection_note: payload.rejection_note } : {}),
                          }),
                        false,
                      )
                    }
                  />
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** An earlier month's plan. It keeps its own copy of that month's actions; one moved to the current month leaves it and is handed up. */
export function PastPlan({
  clientId,
  plan,
  workMonth,
  team,
  onMoved,
  rejectionReasons = REJECTION_REASONS,
  styleNotes,
}: {
  clientId: string;
  plan: TaskPlan;
  workMonth: string;
  team: { email: string; name: string | null }[];
  onMoved: (task: EngineTask) => void;
  rejectionReasons?: RejectionReason[];
  styleNotes?: string | null;
}) {
  const [tasks, setTasks] = useState<EngineTask[]>(plan.tasks);
  const used = new Set(tasks.filter((t) => t.status !== "dropped" && t.status !== "rejected").map((t) => t.page)).size;
  const monthly = plan.allowance.monthly;

  function change(task: EngineTask) {
    if (task.month !== plan.month) {
      setTasks((current) => current.filter((t) => t.id !== task.id));
      onMoved(task);
    } else setTasks((current) => current.map((t) => (t.id === task.id ? task : t)));
  }

  return (
    <EnginePlan
      clientId={clientId}
      month={plan.month}
      workMonth={workMonth}
      firstMonth={plan.first_month ?? null}
      leftover={[]}
      tasks={tasks}
      allowance={{ monthly, used, over: monthly != null && used > monthly }}
      teamwork={plan.teamwork}
      work={plan.work ?? null}
      team={team}
      onTaskChange={change}
      rejectionReasons={rejectionReasons}
      styleNotes={styleNotes}
    />
  );
}

export function EnginePlan({
  clientId,
  month,
  workMonth,
  firstMonth,
  leftover,
  tasks,
  allowance,
  teamwork,
  work: firstWork,
  team,
  onTaskChange,
  rejectionReasons = REJECTION_REASONS,
  styleNotes,
}: {
  clientId: string;
  /** The month whose plan is showing. */
  month: string;
  /** The current month: the one new work is approved for. */
  workMonth: string;
  /** The earliest month with any approved work, so the switcher knows where to stop. */
  firstMonth: string | null;
  /** Unfinished work from earlier months, shown on the current month's plan. */
  leftover: EngineTask[];
  tasks: EngineTask[];
  allowance: Allowance;
  teamwork: TaskPlan["teamwork"];
  work: MonthWork | null;
  team: { email: string; name: string | null }[];
  onTaskChange: (task: EngineTask) => void;
  rejectionReasons?: RejectionReason[];
  styleNotes?: string | null;
}) {
  const { clientSlug } = useParams<{ clientSlug: string }>();
  const planHref = usePlanHref();
  const past = month < workMonth;
  const hasEarlier = firstMonth != null && firstMonth < month;
  const live = tasks.filter((t) => t.status !== "dropped" && t.status !== "rejected");
  const [role, setRole] = useState("");
  const matches = (t: EngineTask) => !role || (t.owner_role ?? "Unassigned") === role;
  const order = (t: EngineTask) => WORK_PRIORITIES.indexOf(t.priority ?? "Normal");
  const visible = live.filter(matches).sort((a, b) => order(a) - order(b));
  const tally = { done: 0, partly: 0, not_started: 0 };
  for (const t of visible) tally[progressOf(t).state] += 1;
  const inactive = tasks.filter(matches).filter((t) => t.status === "rejected" || t.status === "dropped");
  const [restoringId, setRestoringId] = useState<string | null>(null);
  const [restoreError, setRestoreError] = useState<string | null>(null);

  // The counts come from the server, so they are asked for again when a task changes (a part marked done, a subtask ticked, a page seen live).
  const [work, setWork] = useState<MonthWork | null>(firstWork);
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    workAction(clientId, month).then((w) => w && setWork(w));
  }, [tasks, clientId, month]);
  const pct = allowance.monthly ? Math.min(100, (allowance.used / allowance.monthly) * 100) : 0;

  async function restoreTask(task: EngineTask) {
    setRestoringId(task.id);
    setRestoreError(null);
    const r = await updateTaskAction(clientId, task.id, { status: "confirmed" });
    setRestoringId(null);
    if (r.ok) onTaskChange(r.value);
    else setRestoreError(r.error);
  }

  return (
    <div className="mb-6 rounded-xl border border-[#ececec] bg-white p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <span className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
            Monthly plan{past ? " · past month" : ""}
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            {hasEarlier ? (
              <Link
                href={planHref(shiftMonth(month, -1))}
                aria-label={`Previous month: ${monthLabel(shiftMonth(month, -1))}`}
                className="rounded-full border border-[#d3d7d9] bg-white p-1 text-[#223540] hover:bg-[#eef8f7]"
              >
                <ChevronLeft size={16} aria-hidden />
              </Link>
            ) : (
              <span aria-hidden className="rounded-full border border-[#ececec] p-1 text-[#c5cacd]">
                <ChevronLeft size={16} />
              </span>
            )}
            <h2 className="font-[var(--font-heading)] text-lg font-bold text-[#0a0c0f]">Plan for {monthLabel(month)}</h2>
            {past ? (
              <Link
                href={planHref(shiftMonth(month, 1) === workMonth ? null : shiftMonth(month, 1))}
                aria-label={`Next month: ${monthLabel(shiftMonth(month, 1))}`}
                className="rounded-full border border-[#d3d7d9] bg-white p-1 text-[#223540] hover:bg-[#eef8f7]"
              >
                <ChevronRight size={16} aria-hidden />
              </Link>
            ) : (
              <span aria-hidden className="rounded-full border border-[#ececec] p-1 text-[#c5cacd]">
                <ChevronRight size={16} />
              </span>
            )}
            {past ? (
              <Link href={planHref(null)} className="ml-1 text-xs font-semibold text-[#00857b] hover:underline">
                This month
              </Link>
            ) : null}
          </div>
        </div>
        {allowance.monthly != null ? (
          <span
            className={`text-sm tabular-nums ${
              allowance.over ? "font-semibold text-amber-800" : "text-[#4a5560]"
            }`}
          >
            {allowance.used} of {allowance.monthly} growth actions
            {allowance.over ? ": over the plan" : ""}
          </span>
        ) : (
          <span className="text-sm text-[#4a5560]">{allowance.used} confirmed</span>
        )}
      </div>

      {allowance.monthly != null ? (
        <div className="mt-2 h-1.5 rounded-full bg-[#eef0f1]">
          <div
            className={`h-1.5 rounded-full ${allowance.over ? "bg-amber-500" : "bg-[#00a99d]"}`}
            style={{ width: `${pct}%` }}
          />
        </div>
      ) : null}

      <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
        <label>Show work for
          <select value={role} onChange={e => setRole(e.target.value)}
            className="ml-2 rounded-lg border border-[#d3d7d9] bg-white px-3 py-1.5">
            <option value="">All teams</option>
            {[...WORK_ROLES, "Unassigned"].map(r => <option key={r}>{r}</option>)}
          </select>
        </label>
        <span className="text-xs text-[#4a5560]">High priority first</span>
      </div>
      {visible.length > 0 ? (
        <p className="mt-2 text-sm text-[#4a5560]">
          <strong className="text-[#0a0c0f]">
            {visible.length} action{visible.length === 1 ? "" : "s"} approved
          </strong>{" "}
          · {tally.done} done · {tally.partly} partly done · {tally.not_started} not started
        </p>
      ) : null}

      {past ? (
        <p className="mt-1 text-xs text-[#7a838c]">
          This is what was approved for {monthLabel(month)}. New work is approved for {monthLabel(workMonth)}; a part finished late can still
          be marked done here.
        </p>
      ) : (
        <Leftover
          // A fresh read of the plan starts the list again, so it shows what is saved.
          key={leftover.map((t) => `${t.id}:${progressOf(t).done}`).join(",")}
          clientId={clientId}
          initial={leftover}
          matches={matches}
          workMonth={workMonth}
          rejectionReasons={rejectionReasons}
          onMoved={onTaskChange}
        />
      )}

      {clientSlug ? (
        <div className="mt-3">
          <StyleNotesBanner styleNotes={styleNotes} clientSlug={clientSlug} compact />
        </div>
      ) : null}

      {role && !visible.length ? <p className="mt-3 text-sm">No approved work for this team this month.</p> : live.length === 0 ? (
        <p className="mt-3 text-sm text-[#4a5560]">
          {past
            ? `Nothing was approved for ${monthLabel(month)}.`
            : "Nothing confirmed yet. Diagnose a page above and confirm what you want done: it becomes a task here, and from here it goes to Teamwork."}
        </p>
      ) : (
        <ul className="mt-3 divide-y divide-[#f1f2f3] text-sm">
          {visible.map((t) => (
            <TaskRow
              key={t.id}
              clientId={clientId}
              task={t}
              team={team}
              teamwork={teamwork}
              rejectionReasons={rejectionReasons}
              onChange={onTaskChange}
              moveTo={past ? workMonth : null}
            />
          ))}
        </ul>
      )}

      {inactive.length > 0 ? (
        <div className="mt-5 border-t border-[#ececec] pt-4">
          <div className="text-[11px] font-bold uppercase tracking-[0.12em] text-[#7a838c]">
            Rejected &amp; dropped ({inactive.length})
          </div>
          {restoreError ? (
            <p role="alert" className="mt-2 text-xs text-red-800">
              {restoreError}
            </p>
          ) : null}
          <ul className="mt-2 space-y-2 text-xs">
            {inactive.map((t) => {
              const reasonLabel =
                t.rejection_reason_label ??
                rejectionReasons.find((r) => r.key === t.rejection_reason)?.label ??
                t.rejection_reason;
              return (
                <li
                  key={t.id}
                  className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-[#ececec] bg-[#f8f8f8] px-3.5 py-2.5"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Pill t={t.status === "rejected" ? "miss" : "warn"}>{t.status}</Pill>
                      {reasonLabel ? <Pill t="info">{reasonLabel}</Pill> : null}
                      <span className="font-semibold text-[#0a0c0f]">{t.title}</span>
                    </div>
                    <div className="mt-1 text-[#4a5560]">
                      “{t.search}” · {shortPage(t.page)}
                      {t.rejected_at ? ` · ${formatDay(t.rejected_at, true)}` : ""}
                      {t.rejected_by ? ` by ${t.rejected_by.split("@")[0]}` : ""}
                    </div>
                    {t.rejection_note ? <p className="mt-1 text-[#171a22]">{t.rejection_note}</p> : null}
                  </div>
                  <button
                    type="button"
                    disabled={restoringId === t.id}
                    onClick={() => restoreTask(t)}
                    className="cursor-pointer rounded-full border border-[#d3d7d9] bg-white px-3 py-1 text-xs font-semibold text-[#223540] hover:bg-[#eef8f7] disabled:opacity-50"
                  >
                    {restoringId === t.id ? "Restoring…" : "Restore"}
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}

      {work && work.parts > 0 ? <ByTool work={work} past={past} /> : null}
    </div>
  );
}
