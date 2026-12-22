import assert from "node:assert/strict";
import test from "node:test";
import type { EngineTask } from "../lib/engine";
import type { ShData, ShPageIssue } from "../lib/site-health";
import { defaults, draftFinding, existingTask, planFindings } from "../lib/site-health-plan";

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
