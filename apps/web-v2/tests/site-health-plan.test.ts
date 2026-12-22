import assert from "node:assert/strict";
import test from "node:test";
import { growthPages, type EngineTask } from "../lib/engine";
import type { ShData, ShPageIssue } from "../lib/site-health";
import { defaults, draftFinding, existingTask, planFindings, strategyCheck } from "../lib/site-health-plan";

const url = "https://shop.example/Tools?item=3";
const seo: ShPageIssue = {
  key: "schema", source: "seo", severity: "medium", label: "Structured data",
  problem: "Missing markup", fix: "Add product markup",
};
const geo: ShPageIssue = { ...seo, source: "geo", severity: "high", problem: "Missing price", fix: "Include price" };
const audit = {
  by_page: [{ url, issues: [seo, geo, { ...seo, key: "missing_titles" }] }],
  site_wide: [{ ...seo, key: "site_files" }],
} as ShData;
const findings = planFindings(audit, "shop.example");

test("schema is one task with both sets of evidence, independent of the content task", () => {
  assert.equal(findings.length, 3);
  const [schema, title, site] = findings;
  assert.deepEqual(defaults(schema), { role: "Technical SEO/GEO", priority: "High" });
  assert.equal(defaults(title).role, "Content");
  assert.equal(site.page, "https://shop.example/");
  assert.ok(site.siteWide);
  const draft = draftFinding(schema, "2026-12-02", "Developer", "Normal");
  assert.equal(draft.owner_role, "Developer");
  assert.equal(draft.priority, "Normal");
  assert.deepEqual(draft.steps, [seo.fix, geo.fix]);
  assert.ok(draft.why?.includes(geo.problem) && draft.why.includes(seo.problem));
  assert.ok(draft.evidence[0].includes("2026-12-02"));
  assert.equal(draft.page, url);
  assert.match(draft.done_when ?? "", /fresh crawl/);
});

test("only matching active tasks prevent approval", () => {
  const task = { page: url, rule_id: findings[0].rule, status: "confirmed" } as EngineTask;
  assert.equal(existingTask([task], findings[0]), task);
  assert.equal(existingTask([task], findings[1]), undefined);
  assert.equal(existingTask([{ ...task, page: url.toLowerCase() }], findings[0]), undefined);
  assert.equal(existingTask([{ ...task, status: "dropped" }], findings[0]), undefined);
  assert.equal(existingTask([{ ...task, status: "rejected" }], findings[0]), undefined);
});


test("maintenance is free, strategic work counts once per API page across spellings", () => {
  const t = { status: "confirmed", page: url, growth_page: null } as EngineTask;
  assert.equal(growthPages([t]), 0);
  assert.equal(growthPages([t, { ...t, growth_page: url }, { ...t, page: url + "/", growth_page: url },
    { ...t, growth_page: "other", status: "dropped" }]), 1);
});

test("prioritize a confirmed conversion path without asserting lost leads", () => {
  const broken = { ...seo, key: "links" };
  const context = { priority_page: true, conversion: false, reason: "Priority page.", next_step: "Test the path." };
  const row = { issues: [broken], highest_severity: broken.severity, issue_count: 1, seo_count: 1, geo_count: 0 };
  const [first, other] = planFindings({ ...audit, planning_focus: "leads", maintenance_rules: ["SH-slinks"],
    site_wide: [], by_page: [ { ...row, url: url + "4" }, { ...row, url, planning_context: context } ]
  }, "shop.example");
  assert.equal(first.page, url);
  assert.equal(defaults(first).priority, "High");
  assert.equal(defaults(other).priority, "Normal");
  const why = draftFinding(first, "2026-12-01", "Technical SEO/GEO", "Low").why!;
  assert.match(why, /Maintenance.*traffic, leads.*Priority page/);
  assert.match(strategyCheck(first) ?? "", /Test the path/);
  assert.doesNotMatch(why, /Test the path/);
  assert.doesNotMatch(why, /lost leads/);
});
