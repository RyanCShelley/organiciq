"""A growth action is one page worked together for one topic, counted as one against the plan."""

from __future__ import annotations

from datetime import date

from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlPageSnapshot
from app.models.engine_task import EngineTask
from app.models.gsc import FactGscQueryPage
from app.models.watchlist import WatchlistBucket, WatchlistKeyword
from app.services import growth_action as ga
from tests.conftest import client_header

SEP = "2026-09"
COLL = "https://shop.example/collections/spf"
PROD = "https://shop.example/products/spf-30"
BLOG = "https://shop.example/blogs/sun"


def gsc(db, client_a, query, url, impressions, clicks=1, position=8.0):
    db.add(
        FactGscQueryPage(
            client_id=client_a.id, date=date(2026, 8, 10), query=query, raw_url=url, normalized_url=url,
            country="usa", device="DESKTOP", impressions=impressions, clicks=clicks, ctr=0, average_position=position,
        )
    )


def crawled(db, client_a, url, title):
    db.add(FactCrawlPageSnapshot(client_id=client_a.id, source=CRAWL_SOURCE_FIRST_PARTY, snapshot_date=date(2026, 10, 1),
                                 raw_url=url, normalized_url=url, indexable=True, title=title))


def watch(db, client_a, keyword="natural sunscreen", prompt="Best natural sunscreen for sensitive skin?"):
    b = WatchlistBucket(client_id=client_a.id, name="Sunscreen", name_key="sunscreen", sort_order=0)
    db.add(b)
    db.flush()
    db.add(WatchlistKeyword(client_id=client_a.id, bucket_id=b.id, keyword=keyword, keyword_key=keyword, paired_ai_prompt=prompt))
    db.commit()


def data(db, client_a):
    gsc(db, client_a, "natural sunscreen", COLL, 3000, position=13)
    gsc(db, client_a, "all natural sunscreen", COLL, 600, position=19)
    gsc(db, client_a, "natural sunscreen spf 30", PROD, 160, position=9)
    gsc(db, client_a, "natural sunscreen reviews", BLOG, 4000, position=30)
    gsc(db, client_a, "tanning oil", "https://shop.example/oil", 9000)  # not the topic
    crawled(db, client_a, COLL, "Sunscreen | Natural Sunscreen | Shop")
    crawled(db, client_a, PROD, "SPF 30 Mineral Sunscreen")
    db.commit()


# ── choosing the page ────────────────────────────────────────────────────────


def test_a_low_impression_page_is_still_listed_and_can_be_chosen(db, client_a, monkeypatch):
    data(db, client_a)
    small = "https://shop.example/blogs/small"
    gsc(db, client_a, "natural sunscreen for pilots", small, 6, clicks=0, position=5.2)
    db.commit()
    monkeypatch.setattr(ga, "PAGES_SHOWN", 2)
    out = ga.topic_pages(db, client_a, SEP, "natural sunscreen", include=small)
    assert [p["url"] for p in out["pages"]][-1] == small and len(out["pages"]) == 3
    assert all(p["url"] != small for p in ga.topic_pages(db, client_a, SEP, "natural sunscreen")["pages"])


def test_the_page_with_the_most_impressions_is_recommended_and_a_title_that_says_the_topic_counts_extra(db, client_a):
    data(db, client_a)
    out = ga.topic_pages(db, client_a, SEP, "Natural  Sunscreen")
    assert out["keyword"] == "natural sunscreen" and out["total_pages"] == 3
    by = {p["url"]: p for p in out["pages"]}
    assert by[COLL]["impressions"] == 3600 and by[COLL]["searches"] == 2 and by[COLL]["top_search"] == "natural sunscreen"
    assert by[COLL]["title_says_topic"] is True and by[COLL]["score"] == 5400.0
    assert by[PROD]["title_says_topic"] is False
    # The blog has more raw impressions than the collection's 3,600 but not 1.5 times more... it is the larger, and its title is unknown.
    assert out["recommended"] == (BLOG if by[BLOG]["score"] > by[COLL]["score"] else COLL)
    assert "tanning oil" not in str(out)


def test_a_title_that_says_the_topic_beats_a_slightly_bigger_page_that_does_not(db, client_a):
    gsc(db, client_a, "natural sunscreen", COLL, 1000)
    gsc(db, client_a, "natural sunscreen", PROD, 1300)
    crawled(db, client_a, COLL, "Natural Sunscreen")
    crawled(db, client_a, PROD, "SPF 30")
    db.commit()
    assert ga.topic_pages(db, client_a, SEP, "natural sunscreen")["recommended"] == COLL


def test_brand_searches_are_left_out_of_the_choice(db, client_a):
    client_a.client_name = "Shop Example"
    db.commit()
    gsc(db, client_a, "shop example natural sunscreen", PROD, 9000)
    gsc(db, client_a, "natural sunscreen", COLL, 100)
    db.commit()
    assert [p["url"] for p in ga.topic_pages(db, client_a, SEP, "natural sunscreen")["pages"]] == [COLL]


# ── the bundle ───────────────────────────────────────────────────────────────
# These use the article: a collection page is never given a question to answer at its top (test_growth_action_context).


def fake_diagnosis(suggestions, prescriptions=(), skipped=()):
    def diagnose(search, url, row, evidence):
        return {"read": {"ok": True}, "suggestions": list(suggestions), "prescriptions": list(prescriptions),
                "skipped_suggestions": list(skipped), "observations": [], "page_facts": {"h1": "SUN CARE"}}
    return diagnose


def sug(id_, title="t", steps=("do it",), evidence=()):
    return {"id": id_, "title": title, "why": "w", "steps": list(steps), "evidence": list(evidence), "confidence": "unconfirmed"}


def reading(primary, secondary=None, *, mixed=False, need=None, evidence=("7 of 10 results are of one kind",), **extra):
    """A results-page reading as the model would return it, passed through the same checks."""
    from app.decisions import serp_intent

    raw = {"primary": primary, "secondary": secondary, "mixed": mixed, "confidence": "high", "evidence": list(evidence), "consumer_need": need, **extra}
    return serp_intent._clean(raw, item_types=["organic"], serp_date="2026-10-01", labels=[])


def build(db, client_a, diagnosis, page=None, **kw):
    """The bundle's own mechanics, on a search read as informational. The intent-matched part is tested in test_growth_action_context."""
    out = ga.build(db, client_a, SEP, "natural sunscreen", page=page, diagnose=diagnosis, evidence_for=lambda s, u: {},
                   signals_for=lambda s: {"reading": reading("informational")}, **kw)
    if out.get("parts"):
        out["parts"] = [p for p in out["parts"] if p["id"] != "IM-1"]
    return out


def test_the_bundle_holds_the_core_parts_that_apply_and_the_extras_the_page_read_found(db, client_a):
    data(db, client_a)
    watch(db, client_a)
    out = build(db, client_a, fake_diagnosis([sug("A-1"), sug("S-1"), sug("S-2"), sug("S-5"), sug("S-3"), sug("S-6")]), page=BLOG)
    assert out["ok"] and out["page"] == BLOG and out["search"] == "natural sunscreen reviews"
    # The searched phrasing is folded into the title and description part: one piece of work on the title, not two. Copy comes before
    # what needs design.
    # One part for the opening, one for the title. On an article read as informational the first part (matched to the searcher, which
    # the helper drops) already says to answer at the top, so a second "answer the question" is not stacked on it.
    assert [p["id"] for p in out["parts"]] == ["S-5", "S-2"]
    assert [p["section"] for p in out["parts"]] == ["copy", "optional"]
    left = {x["id"]: x["reason"] for x in out["left_out"]}
    assert left["A-1"].startswith("Covered by the first part") and left["S-1"].startswith("Folded into")
    assert not {"A-1", "S-1"} & {o["id"] for o in out["optional"]}, "a part covered by another is not offered again as an extra"
    assert [p["core"] for p in out["parts"]] == [False, True]
    assert [o["id"] for o in out["optional"]] == ["S-3"]  # offered to add; S-6 is answered by choosing the page


def test_a_core_part_with_nothing_to_do_is_named_and_not_padded_in(db, client_a):
    data(db, client_a)
    watch(db, client_a, prompt="")
    out = build(db, client_a, fake_diagnosis([sug("S-5")], skipped=[{"id": "S-2", "reason": "No question-shaped search."}]), page=BLOG)
    assert [p["id"] for p in out["parts"]] == ["S-5"]
    assert {x["id"] for x in out["left_out"]} == {"A-1", "S-1", "S-2"}


def test_the_topics_paired_question_stands_in_for_a_core_part_the_page_read_could_not_make(db, client_a):
    data(db, client_a)
    watch(db, client_a)
    out = build(db, client_a, fake_diagnosis([sug("S-1")], skipped=[{"id": "A-1", "reason": "No LLM visibility run has been done."}]), page=BLOG)
    by = {p["id"]: p for p in out["parts"]}
    assert "Best natural sunscreen for sensitive skin?" in " ".join(by["S-2"]["steps"])
    assert [p["id"] for p in out["parts"]] == ["S-1", "S-2"]
    assert next(x for x in out["left_out"] if x["id"] == "A-1")["reason"].startswith("Covered by the first part")


def test_faq_markup_is_offered_and_never_selected_for_the_person(db, client_a):
    data(db, client_a)
    watch(db, client_a)
    v7 = {"action_id": "V-7", "title": "Mark up the FAQ", "why": "It has one", "steps": ["Add FAQPage"], "evidence": []}
    out = build(db, client_a, fake_diagnosis([sug("A-1"), sug("S-1")], prescriptions=[v7]), page=BLOG)
    assert [p["id"] for p in out["parts"]] == ["S-1"], "markup is not a growth lever by default"
    offered = next(p for p in out["optional"] if p["id"] == "V-7")
    assert offered["confirmed_by_rule"] is True and offered["role"] == "optional"


def test_a_page_that_does_not_show_for_the_topic_is_refused(db, client_a):
    data(db, client_a)
    watch(db, client_a)
    assert "does not show for this topic" in build(db, client_a, fake_diagnosis([]), page="https://shop.example/other")["error"]
    unreadable = lambda s, u, r, e: {"read": {"ok": False, "error": "timed out"}}
    assert "No page shows" in ga.build(db, client_a, SEP, "nothing here", page=None, diagnose=unreadable, evidence_for=lambda s, u: {})["error"]


def test_the_draft_is_one_task_with_every_part_as_a_headed_checklist(db, client_a):
    data(db, client_a)
    watch(db, client_a, prompt="")
    bundle = build(db, client_a, fake_diagnosis([sug("S-3", steps=("Tighten it",)), sug("S-1", steps=("Say it",), evidence=("quoted",))]), page=BLOG)
    d = ga.draft(bundle, "2026-10")
    # The task is named for the search it was built on, not the watchlist keyword that led to it.
    assert d["kind"] == "growth_action" and d["rule_id"] == "GA" and d["search"] == "natural sunscreen reviews" and d["page"] == BLOG
    assert d["title"] == "Growth action: /blogs/sun for “natural sunscreen reviews”"
    assert d["steps"] == ["# 1. Use the phrasing people search", "Say it"]
    assert d["why"].startswith("Help this ") and "“natural sunscreen reviews”" in d["why"] and "average position" in d["why"]
    assert "Use the phrasing people search: quoted" in d["evidence"] and not any("best position" in e for e in d["evidence"])


# ── the plan counts pages ────────────────────────────────────────────────────


def test_a_growth_action_and_other_tasks_on_one_page_are_one_against_the_allowance(client, db, client_a, admin_user):
    h = client_header(client_a.id, admin_user.email)
    base = {"month": "2026-10", "search": "natural sunscreen", "title": "t"}
    r1 = client.post("/v2/engine/tasks", json={**base, "kind": "growth_action", "rule_id": "GA", "page": COLL, "steps": ["# 1. Answer", "Write it"]}, headers=h)
    r2 = client.post("/v2/engine/tasks", json={**base, "kind": "suggestion", "rule_id": "S-5", "page": COLL}, headers=h)
    r3 = client.post("/v2/engine/tasks", json={**base, "kind": "growth_action", "rule_id": "GA", "page": PROD}, headers=h)
    assert r1.json()["allowance"]["used"] == 1 and r2.json()["allowance"]["used"] == 1 and r3.json()["allowance"]["used"] == 2
    assert client.get("/v2/engine/tasks?month=2026-10", headers=h).json()["allowance"]["used"] == 2
    # Dropping every task on a page gives it back.
    for t in client.get("/v2/engine/tasks?month=2026-10", headers=h).json()["tasks"]:
        if t["page"] == PROD:
            client.patch(f"/v2/engine/tasks/{t['id']}", json={"status": "dropped"}, headers=h)
    assert client.get("/v2/engine/tasks?month=2026-10", headers=h).json()["allowance"]["used"] == 1


def test_the_teamwork_text_of_a_growth_action_lists_each_part_with_its_checklist(client, db, client_a, admin_user):
    h = client_header(client_a.id, admin_user.email)
    task = client.post(
        "/v2/engine/tasks",
        json={"month": "2026-10", "search": "natural sunscreen", "title": "Growth action: /collections/spf", "kind": "growth_action",
              "rule_id": "GA", "page": COLL, "steps": ["# 1. Answer the question at the top", "Write it", "# 2. Add a short FAQ", "Add three"]},
        headers=h,
    ).json()["task"]
    text = client.get(f"/v2/engine/tasks/{task['id']}/text", headers=h).json()["text"]
    assert "1. Answer the question at the top\n  [ ] Write it" in text and "2. Add a short FAQ\n  [ ] Add three" in text
    assert "A growth action from the Decision engine" in text


def test_the_routes_choose_pages_and_refuse_a_bad_month(client, db, client_a, admin_user):
    data(db, client_a)
    watch(db, client_a)
    h = client_header(client_a.id, admin_user.email)
    assert client.get("/v2/engine/topic-pages?keyword=natural sunscreen&month=2026-09", headers=h).json()["recommended"]
    assert client.get("/v2/engine/topic-pages?keyword=x&month=bad", headers=h).status_code == 400


# ── a candidate's topic ──────────────────────────────────────────────────────


def test_a_search_takes_the_longest_watchlist_keyword_it_contains_else_it_is_its_own_topic(db, client_a):
    watch(db, client_a, keyword="natural sunscreen")
    got = ga.resolve_topic(db, client_a, SEP, "best natural sunscreen spf 30", PROD)
    assert got == {"keyword": "natural sunscreen", "source": "the watchlist keyword it contains"}
    assert ga.resolve_topic(db, client_a, SEP, "natural self tanner", PROD) == {"keyword": "natural self tanner", "source": "the search itself"}


def test_a_page_from_the_traffic_or_leads_list_takes_its_top_non_brand_search(db, client_a):
    client_a.client_name = "Shop Example"
    db.commit()
    watch(db, client_a, keyword="natural sunscreen")
    gsc(db, client_a, "shop example spf 30", PROD, 9000)  # brand: ignored
    gsc(db, client_a, "natural sunscreen spf 30", PROD, 400)
    gsc(db, client_a, "mineral sunscreen", PROD, 100)
    db.commit()
    got = ga.resolve_topic(db, client_a, SEP, "(page)", PROD)
    assert got["keyword"] == "natural sunscreen" and "top search" in got["source"]
    assert ga.resolve_topic(db, client_a, SEP, "(page)", "https://shop.example/none")["keyword"] is None


def test_the_route_returns_the_topic_and_its_pages(client, db, client_a, admin_user):
    data(db, client_a)
    watch(db, client_a)
    h = client_header(client_a.id, admin_user.email)
    out = client.get(f"/v2/engine/topic-for?search=natural sunscreen spf 30&page={PROD}&month=2026-09", headers=h).json()
    assert out["keyword"] == "natural sunscreen" and out["pages"]["recommended"]
    none = client.get("/v2/engine/topic-for?search=(page)&page=https://shop.example/none&month=2026-09", headers=h).json()
    assert none["keyword"] is None and none["pages"] is None


def test_a_link_count_alone_does_not_make_a_task(db, client_a):
    data(db, client_a)
    watch(db, client_a, prompt="")
    v4 = {"action_id": "V-4", "title": "Add internal links to the page that owns “natural sunscreen”", "why": "0 links", "steps": ["Link from the donors"], "evidence": ["0 editorial inbound"]}
    out = build(db, client_a, fake_diagnosis([sug("S-1")], prescriptions=[v4]), page=BLOG)
    assert [p["id"] for p in out["parts"]] == ["S-1"] and "V-4" not in [p["id"] for p in out["optional"]]
    held = next(x for x in out["left_out"] if x["id"] == "V-4")
    assert "how many links a page has is not a reason" in held["reason"] and "internal link tool" in held["reason"]


def test_a_page_level_suggestion_from_traffic_or_leads_joins_the_action_when_it_is_the_candidates_page(db, client_a):
    data(db, client_a)
    watch(db, client_a, prompt="")
    leads_s = sug("L-S2", title="Check the way to an order", steps=("Look at the next step",))
    out = build(db, client_a, fake_diagnosis([sug("S-1")]), page=BLOG, extra_suggestions=[leads_s])
    assert [p["id"] for p in out["parts"]] == ["S-1", "L-S2"] and out["parts"][1]["name"] == "Check the way to an order"


# ── what the strategist's review of four real tasks changed ───────────────────


def test_a_finding_is_data_at_the_foot_and_an_optional_part_says_so(db, client_a):
    data(db, client_a)
    watch(db, client_a, prompt="")
    lost = {"id": "T-S1", "title": "Start with the searches that lost the most", "why": "These fell.", "steps": ["“spf”: 90 to 40 impressions, 3 to 1 clicks, position 4 to 9", "Open each in Search Console."], "evidence": ["2 searches lost clicks"]}
    bundle = ga.build(
        db, client_a, SEP, "natural sunscreen", page=BLOG, diagnose=fake_diagnosis([sug("S-5", steps=("Rewrite it",)), sug("S-2", steps=("Add them",))]),
        evidence_for=lambda s, u: {}, extra_suggestions=[lost],
    )
    assert {p["id"]: p["section"] for p in bundle["parts"]}["T-S1"] == "data"
    d = ga.draft(bundle, "2026-10")
    headings = [line for line in d["steps"] if line.startswith("# ")]
    assert not any("lost the most" in h for h in headings), "a finding asks for no change, so it is not a checklist"
    assert ga.heading({"id": "S-2", "name": "Add a short FAQ"}) == "Optional: Add a short FAQ" and ga.heading({"id": "S-5", "name": "Reread the title"}) == "Reread the title"
    assert any(e.startswith("Finding: Start with the searches that lost the most") for e in d["evidence"])


def test_the_strategists_note_leads_the_goal_and_the_style_guide_is_not_pasted_in(db, client_a):
    data(db, client_a)
    watch(db, client_a, prompt="")
    client_a.style_notes = "Never say cheap. " * 40
    bundle = ga.build(db, client_a, SEP, "natural sunscreen", page=BLOG, diagnose=fake_diagnosis([sug("S-5")]), evidence_for=lambda s, u: {},
                      note="Target the Southeast, do not restrict to Florida", exclude_terms=["Florida"])
    d = ga.draft(bundle, "2026-10")
    assert d["why"].startswith("Strategist note: Target the Southeast, do not restrict to Florida")
    assert not any("Never say cheap" in e for e in d["evidence"]) and "Excluded terms, not to be used: florida" in d["evidence"]


def test_too_few_impressions_is_nothing_recommended_unless_the_term_is_a_target(db, client_a):
    gsc(db, client_a, "mechanical contractors in florida", PROD, 7)
    db.commit()
    args = dict(page=PROD, search="mechanical contractors in florida", diagnose=fake_diagnosis([sug("S-5")]), evidence_for=lambda s, u: {})
    out = ga.build(db, client_a, SEP, "mechanical contractors in florida", **args)
    assert out["ok"] and out["parts"] == [] and "7 impressions" in out["nothing_recommended"]["reason"]
    aimed = ga.build(db, client_a, SEP, "mechanical contractors in florida", target=True, **args)
    assert [p["id"] for p in aimed["parts"]] == ["S-5"]


def test_a_target_term_the_page_does_not_show_for_yet_is_worked_and_says_so(db, client_a):
    data(db, client_a)
    args = dict(page=PROD, search="mechanical contractors southeast", diagnose=fake_diagnosis([sug("S-5")]), evidence_for=lambda s, u: {})
    assert "set it as a target term" in ga.build(db, client_a, SEP, "x", **args)["error"]
    out = ga.build(db, client_a, SEP, "x", target=True, **args)
    assert out["ok"] and [p["id"] for p in out["parts"]] == ["S-5"]
    d = ga.draft(out, "2026-10")
    assert "does not show for this term yet" in d["why"] and d["evidence"][0].startswith("No impressions for “mechanical contractors southeast” yet")


def test_an_excluded_term_and_a_comparison_search_on_a_product_page_are_not_worked(db, client_a):
    gsc(db, client_a, "natural tanning oil", PROD, 400)
    gsc(db, client_a, "best tanning oil", PROD, 400)
    db.commit()
    client_a.excluded_terms = ["natural"]
    args = dict(page=PROD, diagnose=fake_diagnosis([sug("S-5")]), evidence_for=lambda s, u: {})
    banned = ga.build(db, client_a, SEP, "x", search="natural tanning oil", **args)
    assert banned["parts"] == [] and "excluded for this client" in banned["nothing_recommended"]["reason"]
    roundup = ga.build(db, client_a, SEP, "x", search="best tanning oil", **args)
    assert roundup["parts"] == [] and roundup["ideas"][0]["kind"] == "content" and roundup["ideas"][0]["term"] == "best tanning oil"


def test_a_prompt_set_for_the_action_replaces_the_paired_one(db, client_a):
    data(db, client_a)
    watch(db, client_a)
    asked: list = []
    out = ga.build(db, client_a, SEP, "natural sunscreen", page=COLL, diagnose=fake_diagnosis([sug("S-5")]), evidence_for=lambda s, u: {},
                   prompt="Which sunscreens are reef safe?", winners_for=lambda s, i, u, t, own, questions: asked.extend(questions) or {})
    assert out["prompt"] == "Which sunscreens are reef safe?" and out["prompt_source"] == "set for this action"
    paired = ga.build(db, client_a, SEP, "natural sunscreen", page=COLL, diagnose=fake_diagnosis([sug("S-5")]), evidence_for=lambda s, u: {})
    assert paired["prompt"] == "Best natural sunscreen for sensitive skin?" and paired["prompt_source"] == "paired with the watchlist keyword"


def test_the_strategists_note_is_put_to_the_comparison_as_scope_not_as_evidence():
    from app.services import winners

    seen: list[str] = []

    def ask(prompt):
        seen.append(prompt)
        return '{"best_page": {"verdict": "yes", "why": "w"}, "gaps": [], "missing_questions": []}'

    args = dict(search="mechanical contractors", intent={}, page_url="https://x.example/a", page_type="Service", own={},
                search_pages=[{"url": "https://w.example/", "read": True, "title": "W"}], llm_pages=[], llm={}, ask=ask)
    winners.compare(**args, direction="Target the Southeast, do not restrict to Florida")
    winners.compare(**args)
    assert "THE STRATEGIST'S DIRECTION" in seen[0] and "Target the Southeast, do not restrict to Florida" in seen[0] and "it is not evidence about any page" in seen[0]
    assert "STRATEGIST" not in seen[1]
