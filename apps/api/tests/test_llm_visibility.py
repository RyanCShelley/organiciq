from datetime import date
from types import SimpleNamespace

import pytest

from app.core.settings import get_settings
from app.llm_visibility import analyze, platforms, report, runner
from app.models.client import Client
from app.models.llm_visibility import LlmResponse, LlmRun
from app.models.watchlist import WatchlistBucket, WatchlistKeyword

CONFIG = analyze.BrandConfig(
    "Absolutely Natural", ["absolutely natural"], "absolutelynatural.com", [("Rival", ["rival"]), ("Other Co", ["other co"])]
)


# ── analyze ──────────────────────────────────────────────────────────────────


def test_a_short_pattern_matches_whole_words_only():
    assert analyze.find_word("a small shop", "sma") == -1
    assert analyze.find_word("ask sma about it", "sma") == 4
    assert analyze.find_word("sma.", "sma") == 0


def test_brand_position_competitors_and_rank_are_read_from_the_answer():
    text = "Rival is popular. Absolutely Natural makes mineral sunscreen. Other Co too."
    a = analyze.analyze(text, [], CONFIG)
    assert a.brand_mentioned and a.brand_rank == 2
    assert a.all_brands_ordered == ["Rival", "Absolutely Natural", "Other Co"]
    assert a.competitors_mentioned == ["Rival", "Other Co"]
    assert analyze.visibility_type(a) == "Mentioned"


def test_a_domain_in_the_text_or_a_citation_counts_as_a_citation():
    text = "See https://absolutelynatural.com/collections/spf for details."
    a = analyze.analyze(text, [], CONFIG)
    assert a.url_cited and a.cited_urls == ["https://absolutelynatural.com/collections/spf"]
    cited = analyze.analyze("nothing", ["https://x.com", "https://absolutelynatural.com/a"], CONFIG)
    assert cited.url_cited and cited.position == "Source #2 of 2"
    assert analyze.visibility_type(cited) == "Cited"
    both = analyze.analyze("Absolutely Natural " + text, [], CONFIG)
    assert analyze.visibility_type(both) == "Cited + Mentioned"


def test_an_answer_that_names_nobody_is_not_visible():
    a = analyze.analyze("Use any mineral sunscreen.", [], CONFIG)
    assert analyze.visibility_type(a) == "Not visible" and a.brand_rank == 0 and a.position == "Not mentioned"


# ── report ───────────────────────────────────────────────────────────────────


def row(query, platform, vis, cluster="Sun", comps=(), rank=0, mentioned=None, cited=None, other=()):
    return SimpleNamespace(
        query_text=query, platform=platform, visibility_type=vis, topic_cluster=cluster, keyword=query,
        brand_mentioned=vis in ("Mentioned", "Cited + Mentioned") if mentioned is None else mentioned,
        url_cited=vis in ("Cited", "Cited + Mentioned") if cited is None else cited,
        competitors_mentioned=list(comps), brand_rank=rank, other_brands_mentioned=list(other),
    )


def test_errors_are_never_counted():
    rows = [row("q", "ChatGPT", "Mentioned"), row("q", "Gemini", "Error")]
    s = report.summary(rows, None)
    assert s["responses"] == 1 and s["visibility_rate"]["current"] == 1.0


def test_platform_deltas_compare_with_the_previous_run():
    cur = [row("q1", "ChatGPT", "Mentioned"), row("q2", "ChatGPT", "Not visible")]
    prev = [row("q1", "ChatGPT", "Not visible"), row("q2", "ChatGPT", "Not visible")]
    p = report.platform_deltas(cur, prev)[0]
    assert p["visibility_rate"] == {"current": 0.5, "previous": 0.0, "delta": 0.5}
    assert p["mentions"]["delta"] == 1
    assert report.platform_deltas(cur, None)[0]["visibility_rate"]["previous"] is None


def test_share_of_voice_is_per_topic_cluster_and_includes_competitors():
    cur = [row("q1", "ChatGPT", "Mentioned", comps=["Rival"]), row("q2", "ChatGPT", "Not visible", comps=["Rival"])]
    sov = {r["brand"]: r for r in report.share_of_voice(cur, None, "Absolutely Natural")}
    assert sov["Absolutely Natural"]["share"]["current"] == 0.5 and sov["Absolutely Natural"]["is_self"]
    assert sov["Rival"]["share"]["current"] == 1.0 and sov["Rival"]["mentions"]["previous"] is None


def test_the_brand_is_listed_in_every_topic_even_when_no_answer_named_it():
    cur = [row("q1", "ChatGPT", "Not visible", comps=["Rival"])]
    sov = {r["brand"]: r for r in report.share_of_voice(cur, None, "Absolutely Natural")}
    assert sov["Absolutely Natural"]["share"]["current"] == 0.0 and sov["Absolutely Natural"]["is_self"]
    assert sov["Rival"]["share"]["current"] == 1.0


def test_query_movers_rank_the_biggest_changes():
    cur = [row("up", "ChatGPT", "Cited + Mentioned"), row("down", "ChatGPT", "Not visible"), row("same", "ChatGPT", "Mentioned")]
    prev = [row("up", "ChatGPT", "Not visible"), row("down", "ChatGPT", "Mentioned"), row("same", "ChatGPT", "Mentioned")]
    m = report.movers(report.query_summary(cur, prev))
    assert [r["query"] for r in m["improved"]] == ["up"] and m["improved"][0]["change"] == 2
    assert [r["query"] for r in m["declined"]] == ["down"] and m["declined"][0]["change"] == -1


def test_a_first_run_has_no_movers():
    assert report.movers(report.query_summary([row("q", "ChatGPT", "Mentioned")], None)) == {"improved": [], "declined": []}


# ── runner ───────────────────────────────────────────────────────────────────


def _watch(db, client: Client, pairs):
    b = WatchlistBucket(client_id=client.id, name="Sunscreen", name_key="sunscreen", sort_order=0)
    db.add(b)
    db.flush()
    for kw, prompt in pairs:
        db.add(WatchlistKeyword(client_id=client.id, bucket_id=b.id, keyword=kw, keyword_key=kw, paired_ai_prompt=prompt))
    db.commit()


def test_prompts_come_from_the_watchlist_and_blank_or_repeated_ones_are_dropped(db, client_a):
    _watch(db, client_a, [("a", "Best  mineral sunscreen?"), ("b", "  "), ("c", None), ("d", "best mineral sunscreen?")])
    items = runner.prompts_for(db, client_a)
    assert [i["prompt"] for i in items] == ["Best mineral sunscreen?"] and items[0]["cluster"] == "Sunscreen"


def test_a_brand_is_spotted_by_its_name_and_domain_and_competitors_by_theirs(db, client_a):
    client_a.client_name = "Absolutely Natural"
    client_a.domain = "absolutelynatural.com"
    client_a.competitor_domains = ["https://www.mineralfusion.com/shop"]
    db.commit()
    config = runner.brand_config(db, client_a)
    assert config.brand_patterns == ["absolutely natural", "absolutelynatural", "absolutelynatural.com"]
    assert config.competitors == [("Mineralfusion", ["mineralfusion", "mineralfusion.com"])]


@pytest.fixture
def keys(monkeypatch):
    s = get_settings()
    for name in ("openai_api_key", "perplexity_api_key"):
        monkeypatch.setattr(s, name, "k")
    monkeypatch.setattr(s, "gemini_api_key", "")
    monkeypatch.setattr(s, "anthropic_api_key", "")


def test_a_run_asks_each_prompt_on_each_keyed_platform_and_keeps_every_answer(db, client_a, keys, monkeypatch):
    client_a.client_name, client_a.domain = "Absolutely Natural", "absolutelynatural.com"
    db.commit()
    _watch(db, client_a, [("a", "p1"), ("b", "p2")])

    def fake(platform, prompt, reading=None):
        if platform == "perplexity" and prompt == "p2":
            raise platforms.PlatformError("boom")
        return platforms.PlatformAnswer(text="Absolutely Natural is good.", input_tokens=100_000, output_tokens=50_000, searches=1 if reading == "search" else 0)

    monkeypatch.setattr(platforms, "ask", fake)
    run = runner.run_for_client(db, client_a, triggered_by="test")
    # ChatGPT is asked twice a prompt (from memory, and with web search on); Perplexity always searches, so once.
    assert run.status == "completed" and run.total_calls == 6 and run.total_errors == 1
    rows = db.query(LlmResponse).filter(LlmResponse.run_id == run.id).all()
    assert len(rows) == 6
    assert sorted((r.platform, r.reading) for r in rows if r.query_text == "p1") == [("ChatGPT", "memory"), ("ChatGPT", "search"), ("Perplexity", "search")]
    assert {r.model for r in rows} == {"gpt-6-luna", "perplexity/sonar"}
    assert {r.platform for r in rows} == {"ChatGPT", "Perplexity"}
    bad = next(r for r in rows if r.visibility_type == "Error")
    assert bad.platform == "Perplexity" and "boom" in bad.error
    good = next(r for r in rows if r.visibility_type == "Mentioned")
    assert good.topic_cluster == "Sunscreen" and good.full_response == "Absolutely Natural is good."
    assert float(run.estimated_cost_usd) > 0


def test_a_run_with_no_prompts_or_no_keys_says_so(db, client_a, monkeypatch):
    with pytest.raises(runner.NothingToRun, match="no paired AI prompts"):
        runner.run_for_client(db, client_a)
    _watch(db, client_a, [("a", "p1")])
    for name in ("openai_api_key", "perplexity_api_key", "gemini_api_key", "anthropic_api_key"):
        monkeypatch.setattr(get_settings(), name, "")
    with pytest.raises(runner.NothingToRun, match="No AI platform"):
        runner.run_for_client(db, client_a)
    assert db.query(LlmRun).count() == 0


# ── routes and schedule ──────────────────────────────────────────────────────

from tests.conftest import client_header  # noqa: E402


def test_settings_show_what_a_run_will_use_and_can_be_saved(client, db, client_a, admin_user, keys):
    client_a.client_name, client_a.domain = "Absolutely Natural", "absolutelynatural.com"
    client_a.competitor_domains = ["mineralfusion.com"]
    db.commit()
    _watch(db, client_a, [("a", "p1")])
    h = client_header(client_a.id, admin_user.email)
    got = client.get("/v2/llm/settings", headers=h).json()
    assert got["prompts"] == 1 and got["clusters"] == ["Sunscreen"] and got["calls_per_run"] == 3
    assert [p["name"] for p in got["platforms"] if p["enabled"]] == ["ChatGPT", "Perplexity"]

    saved = client.put(
        "/v2/llm/settings",
        json={"brand_name": "Absolutely Natural", "brand_patterns": ["Absolutely Natural", "AN Skincare"],
              "competitors": [{"domain": "mineralfusion.com", "name": "Mineral Fusion", "patterns": ["Mineral Fusion"]}]},
        headers=h,
    )
    assert saved.status_code == 200
    assert saved.json()["brand_patterns"] == ["absolutely natural", "an skincare"]
    assert saved.json()["competitors"][0]["name"] == "Mineral Fusion"
    refused = client.put(
        "/v2/llm/settings",
        json={"brand_name": "x", "brand_patterns": ["x"], "competitors": [{"domain": "other.com", "name": "O", "patterns": ["o"]}]},
        headers=h,
    )
    assert refused.status_code == 400


def test_a_run_is_queued_once_and_refused_with_nothing_to_ask(client, db, client_a, admin_user, keys):
    h = client_header(client_a.id, admin_user.email)
    assert client.post("/v2/llm/run", headers=h).status_code == 400
    _watch(db, client_a, [("a", "p1")])
    assert client.post("/v2/llm/run", headers=h).status_code == 202
    assert client.post("/v2/llm/run", headers=h).status_code == 409


def test_the_overview_is_empty_before_a_run_and_a_run_is_not_readable_from_another_client(client, db, client_a, client_b, admin_user, keys, monkeypatch):
    h = client_header(client_a.id, admin_user.email)
    assert client.get("/v2/llm/overview", headers=h).json()["run"] is None
    _watch(db, client_a, [("a", "p1")])
    monkeypatch.setattr(platforms, "ask", lambda platform, prompt, reading=None: platforms.PlatformAnswer(text="nothing", input_tokens=1, output_tokens=1))
    run = runner.run_for_client(db, client_a)
    out = client.get("/v2/llm/overview", headers=h).json()
    assert out["run"]["id"] == str(run.id) and out["summary"]["responses"] == 2 and out["previous_run"] is None
    # The figures and the list of answers count one reading per platform; asking for all shows both, each marked.
    assert [(a["platform"], a["reading"]) for a in client.get(f"/v2/llm/runs/{run.id}/responses", headers=h).json()] == [("ChatGPT", "search"), ("Perplexity", "search")]
    answers = client.get(f"/v2/llm/runs/{run.id}/responses?readings=all", headers=h).json()
    assert sorted((a["platform"], a["reading"]) for a in answers) == [("ChatGPT", "memory"), ("ChatGPT", "search"), ("Perplexity", "search")]
    assert out["readings"][0] == {"platform": "ChatGPT", "memory": {"answers": 1, "mentioned": 0, "cited": 0}, "search": {"answers": 1, "mentioned": 0, "cited": 0}}
    other = client_header(client_b.id, admin_user.email)
    assert client.get(f"/v2/llm/runs/{run.id}/responses", headers=other).status_code == 404


def test_the_schedule_queues_clients_with_prompts_and_not_twice(db, client_a, keys, monkeypatch):
    from app.services import daily_sync

    assert daily_sync.enqueue_due_llm_runs(db)["due"] == 0  # no prompts yet
    _watch(db, client_a, [("a", "p1")])
    assert daily_sync.enqueue_due_llm_runs(db)["enqueued"] == 1
    assert daily_sync.enqueue_due_llm_runs(db)["enqueued"] == 0
    for name in ("openai_api_key", "perplexity_api_key"):
        monkeypatch.setattr(get_settings(), name, "")
    assert daily_sync.enqueue_due_llm_runs(db)["due"] == 0


def test_gemini_is_asked_with_little_thinking_so_the_answer_is_not_cut_off(monkeypatch):
    sent = {}

    def fake_post(url, *, headers, body, label):
        sent.update(body, url=url)
        return {"candidates": [{"content": {"parts": [{"text": "hidden", "thought": True}, {"text": "ok"}]}}], "usageMetadata": {"candidatesTokenCount": 5, "thoughtsTokenCount": 7}}

    monkeypatch.setattr(platforms, "_post", fake_post)
    answer = platforms._gemini("hi", "k", "memory")
    assert answer.text == "ok" and answer.output_tokens == 12 and answer.citations == []
    assert sent["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert "tools" not in sent and "gemini-4-hydrogen" in sent["url"]


def test_gemini_search_answers_carry_the_real_source_addresses(monkeypatch):
    redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"

    def fake_post(url, *, headers, body, label):
        assert body["tools"] == [{"google_search": {}}]
        chunks = [{"web": {"uri": redirect + "a", "title": "acme.com"}}, {"web": {"uri": redirect + "down", "title": "rival.com"}}, {"web": {"uri": redirect + "a", "title": "acme.com"}}]
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}, "groundingMetadata": {"groundingChunks": chunks, "webSearchQueries": ["q1", "q2"]}}]}

    class Head:
        def __init__(self, location):
            self.headers = {"location": location} if location else {}

    monkeypatch.setattr(platforms, "_post", fake_post)
    monkeypatch.setattr(platforms.httpx, "head", lambda url, **kw: Head(None if url.endswith("down") else "https://acme.com/soap"))
    answer = platforms._gemini("hi", "k", "search")
    # A redirect that will not answer falls back to the domain in its title; a repeat is kept once.
    assert answer.citations == ["https://acme.com/soap", "https://rival.com"] and answer.searches == 2


def test_chatgpt_search_sources_leave_out_map_links_and_the_tracking_tag(monkeypatch):
    def fake_post(url, *, headers, body, label):
        assert url.endswith("/v1/responses") and body["tools"] == [{"type": "web_search"}] and body["model"] == "gpt-6-luna"
        notes = [{"type": "url_citation", "url": u} for u in ("https://www.google.com/maps/search/Acme?utm_source=openai", "https://acme.com/soap?utm_source=openai&ref=1", "https://acme.com/soap?ref=1")]
        return {"output": [{"type": "reasoning"}, {"type": "web_search_call"}, {"type": "message", "content": [{"type": "output_text", "text": "ok", "annotations": notes}]}], "usage": {"input_tokens": 9, "output_tokens": 3}}

    monkeypatch.setattr(platforms, "_post", fake_post)
    answer = platforms._openai("hi", "k", "search")
    assert answer.text == "ok" and answer.citations == ["https://acme.com/soap?ref=1"] and answer.searches == 1


def test_claude_and_perplexity_search_answers_are_read(monkeypatch):
    def claude(url, *, headers, body, label):
        assert body["tools"][0]["type"] == "web_search_20250305" and body["model"] == "claude-sonnet-5-5"
        return {
            "content": [{"type": "server_tool_use"}, {"type": "web_search_tool_result", "content": []}, {"type": "text", "text": "Acme "}, {"type": "text", "text": "wins.", "citations": [{"url": "https://acme.com/a"}]}],
            "usage": {"input_tokens": 10, "output_tokens": 4, "server_tool_use": {"web_search_requests": 2}},
        }

    monkeypatch.setattr(platforms, "_post", claude)
    answer = platforms._anthropic("hi", "k", "search")
    assert (answer.text, answer.citations, answer.searches) == ("Acme wins.", ["https://acme.com/a"], 2)

    def perplexity(url, *, headers, body, label):
        assert url.endswith("/v1/agent") and body["model"] == "perplexity/sonar"
        return {
            "output": [{"type": "search_results", "results": [{"url": "https://acme.com/a"}, {"url": "https://rival.com/b"}]}, {"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
            "usage": {"input_tokens": 10, "output_tokens": 4, "cost": {"total_cost": 0.0049}, "tool_calls_details": {"search_web": {"invocation": 1}}},
        }

    monkeypatch.setattr(platforms, "_post", perplexity)
    answer = platforms._perplexity("hi", "k", "search")
    assert (answer.text, answer.citations, answer.searches, answer.cost_usd) == ("ok", ["https://acme.com/a", "https://rival.com/b"], 1, 0.0049)


def test_a_model_named_in_settings_is_the_one_asked_and_the_cost_counts_searches(monkeypatch):
    assert platforms.model("openai") == "gpt-6-luna"
    monkeypatch.setattr(get_settings(), "llm_model_openai", "gpt-7-luna")
    assert platforms.model("openai") == "gpt-7-luna"
    assert platforms.readings_for("perplexity") == ("search",) and platforms.readings_for("gemini") == ("memory", "search")
    assert platforms.cost_usd("anthropic", 1_000_000, 100_000, searches=2) == 2.0 + 1.0 + 0.02


def test_figures_count_the_search_reading_and_fall_back_to_memory_for_older_runs():
    def answer(run, platform, reading):
        return SimpleNamespace(run_id=run, platform=platform, reading=reading)

    old = [answer(1, "ChatGPT", "memory"), answer(1, "Perplexity", "search")]
    new = [answer(2, "ChatGPT", "memory"), answer(2, "ChatGPT", "search"), answer(2, "Perplexity", "search")]
    assert report.headline(old) == old
    assert [(r.platform, r.reading) for r in report.headline(old + new) if r.run_id == 2] == [("ChatGPT", "search"), ("Perplexity", "search")]


def test_the_model_check_says_when_a_model_is_gone_or_a_newer_one_is_out():
    from app.llm_visibility import model_check

    names = ["gpt-6-luna", "gpt-6-luna-healthcare", "gpt-6.3-astra"]
    assert model_check.compare("openai", "gpt-6-luna", names) is None
    newer = model_check.compare("openai", "gpt-6-luna", [*names, "gpt-6.1-luna", "gpt-6.2-luna"])
    assert (newer.kind, newer.newer) == ("newer", "gpt-6.2-luna") and "LLM_MODEL_OPENAI=gpt-6.2-luna" in newer.fix
    assert model_check.compare("anthropic", "claude-sonnet-5-5", ["claude-sonnet-5-5", "claude-sonnet-5", "claude-opus-6"]) is None
    assert model_check.compare("anthropic", "claude-sonnet-5-5", ["claude-sonnet-5-5", "claude-sonnet-6"]).newer == "claude-sonnet-6"
    gone = model_check.compare("gemini", "gemini-4-hydrogen", ["gemini-4-neon"])
    assert gone.kind == "retired" and "no longer lists" in gone.what


def test_extra_prompts_join_the_run_under_their_own_topic_and_are_never_asked_twice(client, db, client_a, admin_user, keys):
    _watch(db, client_a, [("a", "Best mineral sunscreen?")])
    h = client_header(client_a.id, admin_user.email)
    added = client.post(
        "/v2/llm/prompts",
        json={"prompts": [
            {"prompt": "Is Absolutely  Natural any good?", "topic_cluster": "Brand check"},
            {"prompt": "best mineral sunscreen?", "topic_cluster": "Niche"},  # already a watchlist prompt
            {"prompt": "is absolutely natural any good?", "topic_cluster": "Niche"},  # same as the first
        ]},
        headers=h,
    ).json()
    assert added["added"] == 1 and added["skipped"] == 2
    items = runner.prompts_for(db, client_a)
    assert [(i["prompt"], i["cluster"], i["extra"]) for i in items] == [
        ("Best mineral sunscreen?", "Sunscreen", False),
        ("Is Absolutely Natural any good?", "Brand check", True),
    ]
    assert added["settings"]["prompts"] == 2 and added["settings"]["extra_prompts"][0]["topic_cluster"] == "Brand check"


def test_an_extra_prompt_can_be_removed_but_not_by_another_client(client, db, client_a, client_b, admin_user, keys):
    h = client_header(client_a.id, admin_user.email)
    client.post("/v2/llm/prompts", json={"prompts": [{"prompt": "A question?", "topic_cluster": "Niche"}]}, headers=h)
    pid = client.get("/v2/llm/settings", headers=h).json()["extra_prompts"][0]["id"]
    assert client.delete(f"/v2/llm/prompts/{pid}", headers=client_header(client_b.id, admin_user.email)).status_code == 404
    assert client.delete(f"/v2/llm/prompts/{pid}", headers=h).json()["extra_prompts"] == []


# ── prompts that name the brand ──────────────────────────────────────────────


def test_a_prompt_that_says_the_brand_is_asked_by_name_and_only_a_citation_counts():
    assert analyze.names_brand("Is Absolutely Natural sunscreen any good?", CONFIG)
    assert not analyze.names_brand("Which mineral sunscreen is gentle for a toddler?", CONFIG)
    echoed = analyze.analyze("Absolutely Natural? I have no information on that brand.", [], CONFIG)
    assert echoed.brand_mentioned
    assert analyze.visibility_type(echoed, asked_by_name=True) == "Named in prompt"
    cited = analyze.analyze("See https://absolutelynatural.com/p", [], CONFIG)
    assert analyze.visibility_type(cited, asked_by_name=True) == "Cited"


def named(query, platform, vis, cited):
    r = row(query, platform, vis, cited=cited)
    r.asked_by_name = True
    return r


def test_named_prompts_stay_out_of_the_visibility_numbers_and_get_their_own_check():
    rows = [
        row("category q", "ChatGPT", "Not visible"),
        named("Is Absolutely Natural good?", "ChatGPT", "Named in prompt", False),
        named("Is Absolutely Natural good?", "Perplexity", "Cited", True),
        named("Is Absolutely Natural good?", "Gemini", "Error", None),
    ]
    assert report.summary(rows, None)["responses"] == 1 and report.summary(rows, None)["mentions"]["current"] == 0
    assert [r["query"] for r in report.query_summary(rows, None)] == ["category q"]
    check = report.brand_check(rows)
    assert check["platforms"] == [{"platform": "ChatGPT", "answers": 1, "site_cited": 0}, {"platform": "Perplexity", "answers": 1, "site_cited": 1}]
    assert check["prompts"][0]["by_platform"] == {"ChatGPT": "Not cited", "Perplexity": "Cited"}


def test_a_run_marks_prompts_that_name_the_brand(db, client_a, keys, monkeypatch):
    client_a.client_name, client_a.domain = "Absolutely Natural", "absolutelynatural.com"
    db.commit()
    _watch(db, client_a, [("a", "Is Absolutely Natural any good?"), ("b", "Best mineral sunscreen?")])
    monkeypatch.setattr(platforms, "ask", lambda platform, prompt, reading=None: platforms.PlatformAnswer(text="Absolutely Natural, I know little.", input_tokens=1, output_tokens=1))
    run = runner.run_for_client(db, client_a)
    rows = {(r.query_text, r.platform): r for r in db.query(LlmResponse).filter(LlmResponse.run_id == run.id)}
    asked = rows[("Is Absolutely Natural any good?", "ChatGPT")]
    assert asked.asked_by_name is True and asked.visibility_type == "Named in prompt"
    plain = rows[("Best mineral sunscreen?", "ChatGPT")]
    assert plain.asked_by_name is False and plain.visibility_type == "Mentioned"


def test_a_run_is_due_a_week_after_the_last_one_and_not_before(db, client_a, keys):
    from datetime import datetime, timedelta, timezone

    from app.services import daily_sync

    _watch(db, client_a, [("a", "p1")])
    last = LlmRun(client_id=client_a.id, status="completed", started_at=datetime.now(timezone.utc) - timedelta(days=5))
    db.add(last)
    db.commit()
    assert daily_sync.enqueue_due_llm_runs(db)["due"] == 0, "five days is too soon"
    last.started_at = datetime.now(timezone.utc) - timedelta(days=8)
    db.commit()
    assert daily_sync.enqueue_due_llm_runs(db)["enqueued"] == 1, "eight days is a week and more"


def _month_run(db, client, when, answers):
    """A completed run on a date, with answers as (cluster, brand named by us, competitors)."""
    from datetime import datetime, timezone

    run = LlmRun(client_id=client.id, status="completed", started_at=datetime(*when, 12, tzinfo=timezone.utc))
    db.add(run)
    db.flush()
    for i, (cluster, named, rivals) in enumerate(answers):
        db.add(LlmResponse(run_id=run.id, client_id=client.id, query_text=f"q{i}", topic_cluster=cluster, platform="openai", visibility_type="Mentioned" if named else "Not visible",
                           brand_mentioned=named, url_cited=False, competitors_mentioned=rivals, full_response=f"answer {i}"))
    return run


def test_share_of_voice_over_a_month_pools_every_run_and_shows_how_each_run_differed(client, db, client_a, admin_user):
    h = client_header(client_a.id, admin_user.email)
    brand = client.get("/v2/llm/overview", headers=h).json()["brand"]
    _month_run(db, client_a, (2026, 9, 20), [("SPF", False, ["Badger"]), ("SPF", False, ["Badger"])])                     # September: not named at all
    _month_run(db, client_a, (2026, 10, 2), [("SPF", True, ["Badger"]), ("SPF", False, ["Badger"])])                      # 1 of 2
    _month_run(db, client_a, (2026, 10, 9), [("SPF", True, []), ("SPF", True, ["Badger"]), ("SPF", False, ["Badger"]), ("SPF", False, [])])  # 2 of 4
    db.commit()
    out = client.get("/v2/llm/share-of-voice", headers=h).json()
    assert out["month"] == "2026-10" and out["months"] == ["2026-10", "2026-09"] and len(out["runs"]) == 2 and out["previous_runs"] == 1 and out["answers"] == 6
    rows = {r["brand"]: r for r in out["share_of_voice"]}
    assert rows[brand]["share"]["current"] == 0.5 and rows[brand]["mentions"]["current"] == 3 and rows[brand]["responses"] == 6, "3 of the month's 6 answers"
    assert rows[brand]["share"]["previous"] == 0.0 and rows[brand]["share"]["delta"] == 0.5
    assert rows[brand]["by_run"] == [0.5, 0.5] and rows["Badger"]["by_run"] == [1.0, 0.5] and round(rows["Badger"]["share"]["current"], 4) == 0.6667
    september = client.get("/v2/llm/share-of-voice", params={"month": "2026-09"}, headers=h).json()
    assert september["answers"] == 2 and september["previous_runs"] == 0 and next(r for r in september["share_of_voice"] if r["brand"] == brand)["share"]["previous"] is None
    body = client.get("/v2/llm/share-of-voice/responses", params={"month": "2026-10"}, headers=h).json()
    answers = body["answers"]
    assert body["total"] == 6 and len(answers) == 6 and answers[0]["run_started_at"].startswith("2026-10-09") and answers[-1]["run_started_at"].startswith("2026-10-02")
    assert client.get("/v2/llm/share-of-voice", params={"month": "October"}, headers=h).status_code == 400


def test_a_client_with_no_runs_has_an_empty_month_view(client, db, client_a, admin_user):
    out = client.get("/v2/llm/share-of-voice", headers=client_header(client_a.id, admin_user.email)).json()
    assert out["month"] is None and out["months"] == [] and out["share_of_voice"] == []


def test_counts_against_a_month_with_more_runs_are_brought_to_the_same_number_of_runs():
    """A month with 1 run so far against one with 4: 4 mentions then is 1 per run, the same as 1 mention now, not a fall of 3."""
    from app.llm_visibility import report

    pair = report._pair(1, 4, 1 / 4)
    assert pair["previous"] == 1.0 and pair["delta"] == 0.0
    assert report._pair(3, 2)["previous"] == 2 and report._pair(3, None, 0.5)["previous"] is None


def test_a_client_can_switch_the_memory_reading_off(client, db, client_a, admin_user, keys, monkeypatch):
    _watch(db, client_a, [("a", "p1")])
    h = client_header(client_a.id, admin_user.email)
    got = client.get("/v2/llm/settings", headers=h).json()
    assert got["ask_memory"] is True and got["calls_per_run"] == 3
    body = {"brand_name": got["brand_name"], "brand_patterns": got["brand_patterns"], "competitors": [], "ask_memory": False}
    saved = client.put("/v2/llm/settings", json=body, headers=h).json()
    assert saved["ask_memory"] is False and saved["calls_per_run"] == 2
    assert next(p for p in saved["platforms"] if p["key"] == "openai")["readings"] == ["search"]
    # Saving without the switch (an older screen) leaves it as it was.
    del body["ask_memory"]
    assert client.put("/v2/llm/settings", json=body, headers=h).json()["ask_memory"] is False

    monkeypatch.setattr(platforms, "ask", lambda platform, prompt, reading=None: platforms.PlatformAnswer(text="nothing", input_tokens=1, output_tokens=1))
    run = runner.run_for_client(db, client_a)
    rows = db.query(LlmResponse).filter(LlmResponse.run_id == run.id).all()
    assert run.total_calls == 2 and {r.reading for r in rows} == {"search"}
    trend = client.get("/v2/llm/overview", headers=h).json()["trend"]
    assert trend[-1]["all_search"] is True


# ── a run that stops ─────────────────────────────────────────────────────────


def test_an_answer_with_a_nul_character_is_saved_and_does_not_end_the_run(db, client_a, keys, monkeypatch):
    _watch(db, client_a, [("a", "p1")])
    monkeypatch.setattr(platforms, "ask", lambda platform, prompt, reading=None: platforms.PlatformAnswer(text="odd\x00answer", input_tokens=1, output_tokens=1))
    run = runner.run_for_client(db, client_a)
    assert run.status == "completed" and run.total_errors == 0
    assert {r.full_response for r in db.query(LlmResponse).filter(LlmResponse.run_id == run.id)} == {"oddanswer"}


def test_an_answer_that_will_not_save_is_kept_as_an_error_and_the_run_finishes(db, client_a, keys, monkeypatch):
    _watch(db, client_a, [("a", "p1")])
    monkeypatch.setattr(platforms, "ask", lambda platform, prompt, reading=None: platforms.PlatformAnswer(text="fine", input_tokens=1, output_tokens=1))
    real = runner.clean_row
    calls = {"n": 0}

    def bad_once(row):
        calls["n"] += 1
        out = real(row)
        return {**out, "tokens_used": "not a number"} if calls["n"] == 1 else out

    monkeypatch.setattr(runner, "clean_row", bad_once)
    run = runner.run_for_client(db, client_a)
    rows = db.query(LlmResponse).filter(LlmResponse.run_id == run.id).all()
    assert run.status == "completed" and len(rows) == 3 and run.total_errors == 1
    assert sum(1 for r in rows if r.visibility_type == "Error" and "would not save" in r.error) == 1


def test_a_run_left_running_by_a_worker_restart_is_closed_and_the_reason_shown(client, db, client_a, admin_user, keys):
    from app.models.job import SyncJob, SyncJobStatus

    h = client_header(client_a.id, admin_user.email)
    _watch(db, client_a, [("a", "p1")])
    db.add(SyncJob(start_date=date.today(), end_date=date.today(), client_id=client_a.id, source="llm_visibility", status=SyncJobStatus.FAILED,
                   error_message="Timed out after 45 minutes while syncing (stuck job cleared)"))
    db.commit()
    db.add(LlmRun(client_id=client_a.id, platforms=["openai"], total_calls=10))
    db.commit()
    out = client.get("/v2/llm/overview", headers=h).json()
    assert out["running"] is None and out["queued"] is False
    assert out["last_failure"]["status"] == "failed" and "Timed out" in out["last_failure"]["message"]
    assert out["last_failure"]["run_completed"] is False
    assert db.query(LlmRun).filter(LlmRun.client_id == client_a.id).one().status == "failed"


def test_a_run_still_behind_a_live_job_is_left_running(client, db, client_a, admin_user, keys):
    from app.models.job import SyncJob, SyncJobStatus

    h = client_header(client_a.id, admin_user.email)
    db.add(SyncJob(start_date=date.today(), end_date=date.today(), client_id=client_a.id, source="llm_visibility", status=SyncJobStatus.FETCHING))
    db.add(LlmRun(client_id=client_a.id, platforms=["openai"], total_calls=10))
    db.commit()
    out = client.get("/v2/llm/overview", headers=h).json()
    assert out["running"] is not None and out["queued"] is True and out["last_failure"] is None


def test_an_ai_visibility_run_is_given_longer_than_45_minutes_before_it_is_called_stuck(db, client_a):
    from datetime import datetime, timedelta, timezone

    from app.models.job import SyncJob, SyncJobStatus
    from app.services.jobs import fail_stale_active_jobs

    started = datetime.now(timezone.utc) - timedelta(minutes=70)
    llm = SyncJob(start_date=date.today(), end_date=date.today(), client_id=client_a.id, source="llm_visibility", status=SyncJobStatus.FETCHING, started_at=started)
    ga = SyncJob(start_date=date.today(), end_date=date.today(), client_id=client_a.id, source="ga4", status=SyncJobStatus.FETCHING, started_at=started)
    db.add_all([llm, ga])
    db.commit()
    assert [j.source for j in fail_stale_active_jobs(db)] == ["ga4"]
