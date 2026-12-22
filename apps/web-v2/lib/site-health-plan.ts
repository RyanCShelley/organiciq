import type { EngineTask, TaskDraft, WorkRole, WorkPriority } from "./engine";
import type { ShData, ShPageEntry, ShPageIssue } from "./site-health";
import { fixIdForPageIssue, suggestedOwner } from "./site-health-fixes";

// Stable codes fit the task engine's 16-character rule IDs. SEO and GEO share schema.
const codes: Record<string, string> = {
  schema: "schema", missing_titles: "no-title", duplicate_titles: "dup-title",
  missing_descriptions: "no-meta", duplicate_descriptions: "dup-meta",
  dup_titles: "dup-title", dup_descriptions: "dup-meta", titles: "no-title", descriptions: "no-meta",
  extractability: "extract",
};

const actions: Record<string, string> = {
  indexation: "Check whether this page should appear in search and correct its indexing settings",
  errors: "Repair the broken page or redirect it to the right destination",
  links: "Replace broken internal links",
  redirects: "Shorten the redirect chain",
  schema: "Check and repair the structured data",
  missing_titles: "Write a descriptive page title",
  duplicate_titles: "Make the page title unique",
  missing_descriptions: "Write a meta description",
  duplicate_descriptions: "Make the meta description unique",
  site_files: "Check robots.txt and the sitemap",
  crawler: "Review AI search crawler access",
  extractability: "Make the page’s main answer easy to find",
  entity: "Clarify which organization owns the page",
  trust: "Check authorship and supporting sources",
};

export type Finding = {
  page: string;
  siteWide: boolean;
  fixId: string;
  rule: string;
  issues: ShPageIssue[];
  context?: ShPageEntry["planning_context"];
  focus?: ShData["planning_focus"];
  maintenance?: boolean;
};

export function planFindings(data: ShData, domain: string): Finding[] {
  const groups = new Map<string, Finding>();
  function add(page: string, issue: ShPageIssue, siteWide: boolean, context?: Finding["context"]) {
    const fixId = fixIdForPageIssue(issue);
    const code = codes[issue.key] ?? issue.key;
    const prefix = issue.key === "schema" ? "" : issue.source === "seo" ? "s" : "g";
    const rule = 'SH-' + (siteWide ? 'w' : '') + prefix + code;
    const id = JSON.stringify([page, rule]);
    const group = groups.get(id) ?? { page, siteWide, fixId, rule, issues: [] as ShPageIssue[], context, focus: data.planning_focus, maintenance: data.maintenance_rules?.includes(rule) };
    group.issues.push(issue);
    groups.set(id, group);
  }
  for (const row of data.by_page ?? []) for (const issue of row.issues) add(row.url, issue, false, row.planning_context);
  const root = domain.replace(/^https?:\/\//i, "").split("/")[0];
  if (root) for (const issue of data.site_wide ?? []) add('https://' + root + '/', issue, true);
  return [...groups.values()].sort((a, b) => rank(b) - rank(a));
}

export function existingTask(tasks: EngineTask[], finding: Finding) {
  return tasks.find(t => t.page === finding.page && t.rule_id === finding.rule &&
    t.status !== "rejected" && t.status !== "dropped");
}

function journey(f: Finding) {
  const { key, source } = f.issues[0];
  const stages = new Set<string>();
  if (key !== "dns" && !(key === "links" && source === "seo")) stages.add("visibility");
  if ((source === "seo" && !["schema", "site_files", "dns"].includes(key)) || key === "links") stages.add("traffic");
  if (f.context?.conversion || (f.context?.priority_page && ["links", "errors", "redirects"].includes(key))) stages.add("leads");
  return [...stages];
}

// Severity comes first. Client priority lifts the default one level, then focus breaks ties.
function rank(f: Finding) {
  const priority = f.context?.priority_page;
  const aligned = f.focus && journey(f).includes(f.focus);
  const severity = f.issues.some(i => i.severity === "high") ? 3 : f.issues.every(i => i.severity === "low") ? 1 : 2;
  return severity * 10 + (priority ? 5 : 0) + (aligned ? 2 : 0);
}

function explain(f: Finding) {
  const stages = journey(f);
  const work = f.maintenance == null ? "" : f.maintenance ? "Maintenance · No growth slot used." : "Growth work · Counts once per page.";
  const impact = stages.length ? "May affect " + stages.join(", ") + "." : "Verify access first.";
  const focus = f.focus && stages.includes(f.focus) ? "Matches this month’s " + f.focus + " focus." : "";
  return [work, impact, f.context?.reason, focus].filter(Boolean).join(" ");
}

// A review prompt for the approver, separate from the specialist's Teamwork checklist.
export function strategyCheck(f: Finding) {
  if (f.focus !== "leads" || !f.context || f.siteWide) return null;
  return ["Do the search terms match this page and the customers you want?", f.context.next_step].filter(Boolean).join(" ");
}

export function defaults(finding: Finding): {role: WorkRole; priority: WorkPriority} {
  const issues = finding.issues;
  const score = rank(finding);
  return {
    role: suggestedOwner(issues[0].source, issues[0].key),
    priority: score >= 25 ? "High" : score < 15 ? "Low" : "Normal",
  };
}

export function draftFinding(finding: Finding, crawl: string, role: WorkRole, priority: WorkPriority): TaskDraft {
  const { issues, page, rule, siteWide } = finding;
  const { label, key, source } = issues[0];
  const action = source === "geo" && key === "links" ? "Add relevant links within the page" : actions[key];
  const problems = [...new Set(issues.map(i => [i.subject, i.problem].filter(Boolean).join(" — ")))];
  return {
    kind: "suggestion", rule_id: rule, search: "(page)", page, owner_role: role, priority,
    title: (siteWide ? "Site-wide · " : "") + (action ?? "Review " + label),
    why: [explain(finding), ...problems].join("\n"),
    steps: [...new Set(issues.map(i => i.fix).filter(Boolean))],
    done_when: 'Run a fresh crawl. Confirm “' + label + '” was checked and the issue is gone ' +
      (siteWide ? "across the site." : "on this URL.") + " Record the result before marking it shipped.",
    metric: null, effort_min: null,
    evidence: ["Site Health · " + crawl + " · " + [...new Set(issues.map(i => i.source.toUpperCase()))].join(" + ")],
  };
}
