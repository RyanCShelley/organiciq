"""Search visibility: terms across Google, Bing and SE Ranking, whether they agree, and Google's updates."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.models.bing_stats import FactBingQueryStat
from app.models.gsc import FactGscDaily, FactGscQueryPage
from app.models.seranking import FactSerCompetitorKeyword, FactSerRanking
from app.models.watchlist import WatchlistBucket, WatchlistKeyword
from app.services import google_updates
from tests.conftest import client_header

START, END = date(2026, 10, 1), date(2026, 10, 28)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """The report reads Google's feed; the tests never do."""
    def refuse(*a, **k):
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(google_updates.httpx, "get", refuse)


def gsc(db, client, day, query, impressions, position, clicks=1, url="https://shop.example/spf"):
    db.add(FactGscQueryPage(client_id=client.id, date=day, query=query, raw_url=url, normalized_url=url, country="usa", device="DESKTOP",
                            impressions=Decimal(impressions), clicks=Decimal(clicks), ctr=Decimal(0), average_position=Decimal(position)))


def watch(db, client, name="Sunscreen", *terms):
    b = WatchlistBucket(client_id=client.id, name=name, name_key=name.lower(), sort_order=0)
    db.add(b)
    db.flush()
    for t in terms:
        db.add(WatchlistKeyword(client_id=client.id, bucket_id=b.id, keyword=t, keyword_key=t.lower()))
    db.commit()
    return b


def get(client, client_a, admin_user, path="/v2/search-visibility", **extra):
    params = {"from": START.isoformat(), "to": END.isoformat(), **extra}
    return client.get(path, params=params, headers=client_header(client_a.id, admin_user.email))


def seed(db, client_a):
    watch(db, client_a, "Sunscreen", "Natural Sunscreen", "mineral spf", "tanning oil")
    # This period (Oct 1-28) and the one before (Sep 3-30).
    gsc(db, client_a, date(2026, 10, 6), "natural sunscreen", 200, 4.0, clicks=20)
    gsc(db, client_a, date(2026, 10, 20), "natural sunscreen", 200, 6.0, clicks=10)
    gsc(db, client_a, date(2026, 9, 10), "natural sunscreen", 300, 12.0)
    gsc(db, client_a, date(2026, 10, 7), "mineral spf", 100, 15.0)
    gsc(db, client_a, date(2026, 9, 12), "mineral spf", 100, 9.0)
    gsc(db, client_a, date(2026, 10, 8), "tanning oil", 3, 2.0)  # too few impressions to believe
    gsc(db, client_a, date(2026, 10, 8), "unrelated query", 500, 1.0)
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 10, 5), query="natural sunscreen", query_key="natural sunscreen", impressions=40, clicks=2, avg_impression_position=Decimal("14.0")))
    for day, pos in ((date(2026, 10, 2), 20), (date(2026, 10, 27), 18)):
        db.add(FactSerRanking(client_id=client_a.id, date=day, site_engine_id="1", keyword_id="k1", keyword="Natural Sunscreen", position=Decimal(pos), volume=Decimal(3200), ranking_url="https://shop.example/spf"))
    db.commit()


def test_terms_show_each_source_and_a_move_and_flag_where_the_sources_disagree(client, db, client_a, admin_user):
    seed(db, client_a)
    out = get(client, client_a, admin_user).json()
    by = {t["term"]: t for t in out["terms"]}
    natural = by["Natural Sunscreen"]
    assert natural["google"]["impressions"] == 400 and natural["google"]["position"] == 5.0  # (200*4 + 200*6) / 400
    assert natural["google"]["position_before"] == 12.0 and natural["move"] == 7.0 and natural["band"] == "top10"
    assert natural["bing"]["position"] == 14.0 and natural["ser"]["position"] == 18.0 and natural["ser"]["position_start"] == 20.0
    assert natural["disagree"] == "Google has it at 5, SE Ranking at 18"
    mineral = by["mineral spf"]
    assert mineral["move"] == -6.0 and mineral["disagree"] is None and mineral["band"] == "top20"
    assert by["tanning oil"]["google"]["position"] is None and by["tanning oil"]["band"] == "none", "3 impressions say nothing"


def test_it_says_where_search_console_data_ends(client, db, client_a, admin_user):
    """The range on screen can run past the newest day Google has reported; the report names that day."""
    assert get(client, client_a, admin_user).json()["sources"]["google_through"] is None
    seed(db, client_a)
    assert get(client, client_a, admin_user).json()["sources"]["google_through"] == "2026-10-20"


def test_the_headline_distribution_and_movers(client, db, client_a, admin_user):
    seed(db, client_a)
    out = get(client, client_a, admin_user).json()
    assert out["terms_total"] == 3 and out["now"]["showing"] == 3 and out["now"]["page_one"] == 1
    assert out["now"]["clicks"] == 32 and out["before"]["showing"] == 2
    assert out["distribution"]["now"] == {"top10": 1, "top20": 1, "none": 1} and out["distribution"]["before"]["top20"] == 1
    assert [t["term"] for t in out["winners"]] == ["Natural Sunscreen"] and [t["term"] for t in out["losers"]] == ["mineral spf"]
    assert out["weeks"] and out["series"][0]["impressions"] > 0
    assert "unrelated query" not in str(out["terms"]), "only watchlist terms are counted"


def test_a_bucket_narrows_the_report(client, db, client_a, admin_user):
    seed(db, client_a)
    other = WatchlistBucket(client_id=client_a.id, name="Oils", name_key="oils", sort_order=1)
    db.add(other)
    db.flush()
    db.add(WatchlistKeyword(client_id=client_a.id, bucket_id=other.id, keyword="face oil", keyword_key="face oil"))
    db.commit()
    out = get(client, client_a, admin_user, bucket=str(other.id)).json()
    assert [t["term"] for t in out["terms"]] == ["face oil"] and len(out["buckets"]) == 2


def test_a_term_opens_to_its_pages_competitors_and_features(client, db, client_a, admin_user):
    seed(db, client_a)
    db.add(FactSerCompetitorKeyword(client_id=client_a.id, competitor_domain="badgerbalm.com", keyword="natural sunscreen", position=Decimal(2), fetched_at=date(2026, 10, 15), ranking_url="https://badgerbalm.com/spf"))
    db.add(FactSerCompetitorKeyword(client_id=client_a.id, competitor_domain="old.com", keyword="natural sunscreen", position=Decimal(1), fetched_at=date(2026, 9, 1)))
    db.commit()
    out = get(client, client_a, admin_user, "/v2/search-visibility/term", term="Natural Sunscreen").json()
    assert out["pages"][0]["url"] == "https://shop.example/spf" and out["pages"][0]["impressions"] == 400
    assert [c["domain"] for c in out["competitors"]] == ["badgerbalm.com"], "only the latest read of the competitors"
    assert out["serp"] is None


def test_google_updates_are_read_kept_and_listed_for_the_range(client, db, client_a, admin_user, monkeypatch):
    feed = [
        {"id": "a1", "service_name": "Ranking", "begin": "2026-10-05T16:00:00+00:00", "end": "2026-10-12T08:00:00+00:00", "external_desc": "October 2026 spam update", "uri": "incidents/a1", "most_recent_update": {"text": "Complete."}},
        {"id": "b2", "service_name": "Crawling", "begin": "2026-10-06T16:00:00+00:00", "external_desc": "Crawl hiccup"},
        {"id": "c3", "service_name": "Ranking", "begin": "2026-05-21T16:00:00+00:00", "end": "2026-06-02T12:00:00+00:00", "external_desc": "May 2026 core update"},
    ]

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return feed

    monkeypatch.setattr(google_updates.httpx, "get", lambda *a, **k: Resp())
    out = get(client, client_a, admin_user).json()
    assert [u["title"] for u in out["updates"]] == ["October 2026 spam update"], "ranking updates inside the range only"
    assert out["updates"][0]["end"] == "2026-10-12" and out["updates"][0]["url"].endswith("incidents/a1")
    # Held for a day: the feed is not read again, and a feed that fails leaves what is kept.
    monkeypatch.setattr(google_updates.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert google_updates.refresh(db, now=datetime.now(timezone.utc)) == 0
    assert get(client, client_a, admin_user).json()["updates"][0]["id"] == "a1"


def test_unsung_heroes_surfaces_relevant_rising_and_excludes_brand_and_watchlist(client, db, client_a, admin_user):
    from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlPageSnapshot

    bucket_a = watch(db, client_a, "Sunscreen", "natural sunscreen")
    bucket_b = WatchlistBucket(client_id=client_a.id, name="Lip Care", name_key="lip care", sort_order=1)
    db.add(bucket_b)
    db.flush()
    db.add(WatchlistKeyword(client_id=client_a.id, bucket_id=bucket_b.id, keyword="lip balm", keyword_key="lip balm"))
    db.add(
        FactCrawlPageSnapshot(
            client_id=client_a.id,
            source=CRAWL_SOURCE_FIRST_PARTY,
            snapshot_date=date(2026, 10, 10),
            raw_url="https://shop.example/mineral-sunscreen",
            normalized_url="https://shop.example/mineral-sunscreen",
            indexable=True,
            title="Organic Mineral Sunscreen Guide",
            sections=[{"heading": "Reef Safe Face Sunscreen"}],
        )
    )

    # Prior period [Sep 3 - Sep 30]
    gsc(db, client_a, date(2026, 9, 10), "natural sunscreen", 200, 8.0, clicks=10)
    gsc(db, client_a, date(2026, 9, 12), "reef safe body sunscreen", 20, 18.0, clicks=1)

    # Current period [Oct 1 - Oct 28]
    gsc(db, client_a, date(2026, 10, 6), "natural sunscreen", 300, 5.0, clicks=25)
    gsc(db, client_a, date(2026, 10, 7), "mineral face sunscreen", 250, 7.0, clicks=18, url="https://shop.example/mineral-sunscreen")
    gsc(db, client_a, date(2026, 10, 8), "reef safe body sunscreen", 80, 9.0, clicks=9, url="https://shop.example/mineral-sunscreen")
    # Brand query (client_a.client_name is "Client A" in conftest)
    gsc(db, client_a, date(2026, 10, 9), "client a sunscreen", 500, 1.0, clicks=120)
    # Tracked in bucket B — must stay excluded even when filtering by bucket A
    gsc(db, client_a, date(2026, 10, 10), "lip balm", 400, 3.0, clicks=30)
    # Low-impression noise
    gsc(db, client_a, date(2026, 10, 11), "random xyz", 5, 12.0, clicks=0)
    db.commit()

    out = get(client, client_a, admin_user, bucket=str(bucket_a.id)).json()
    assert [t["term"] for t in out["terms"]] == ["natural sunscreen"], "terms stays strictly watchlist-only"

    heroes_by_key = {h["key"]: h for h in out["unsung_heroes"]}
    assert "mineral face sunscreen" in heroes_by_key
    assert "high_impressions" in heroes_by_key["mineral face sunscreen"]["signals"]
    assert "relevant" in heroes_by_key["mineral face sunscreen"]["signals"]
    assert heroes_by_key["mineral face sunscreen"]["page"] == "https://shop.example/mineral-sunscreen"

    assert "reef safe body sunscreen" in heroes_by_key
    assert "rising" in heroes_by_key["reef safe body sunscreen"]["signals"]
    assert heroes_by_key["reef safe body sunscreen"]["move"] == 9.0
    assert heroes_by_key["reef safe body sunscreen"]["impressions_change_pct"] == 300.0

    assert "client a sunscreen" not in heroes_by_key
    assert "lip balm" not in heroes_by_key
    assert "random xyz" not in heroes_by_key


def test_elevated_bing_kpis_weekly_monday_alignment_and_movers(client, db, client_a, client_b, admin_user):
    watch(db, client_a, "Sunscreen", "natural sunscreen", "mineral spf")
    # Prior period [Sep 3 - Sep 30] — Friday week_starts
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 9, 11), query="natural sunscreen", query_key="natural sunscreen", impressions=100, clicks=4, avg_impression_position=Decimal("18.0")))
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 9, 11), query="mineral spf", query_key="mineral spf", impressions=80, clicks=5, avg_impression_position=Decimal("6.0")))
    # Current period [Oct 1 - Oct 28] — Friday week_starts (truncate to Mondays 2026-10-05 & 2026-10-12)
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 10, 9), query="natural sunscreen", query_key="natural sunscreen", impressions=150, clicks=12, avg_impression_position=Decimal("9.0")))
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 10, 16), query="natural sunscreen", query_key="natural sunscreen", impressions=50, clicks=3, avg_impression_position=Decimal("9.0")))
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 10, 9), query="mineral spf", query_key="mineral spf", impressions=90, clicks=2, avg_impression_position=Decimal("12.0")))
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 10, 9), query="untracked bing query", query_key="untracked bing query", impressions=300, clicks=20, avg_impression_position=Decimal("4.0")))

    # Client B has Bing data and zero watchlist terms
    db.add(FactBingQueryStat(client_id=client_b.id, week_start=date(2026, 10, 9), query="b site query", query_key="b site query", impressions=120, clicks=8, avg_impression_position=Decimal("7.0")))
    db.add(FactBingQueryStat(client_id=client_b.id, week_start=date(2026, 10, 16), query="b site query", query_key="b site query", impressions=140, clicks=10, avg_impression_position=Decimal("5.0")))
    db.commit()

    out = get(client, client_a, admin_user).json()
    assert out["sources"]["has_bing"] is True
    assert out["sources"]["bing_through"] == "2026-10-16"
    assert out["sources"]["bing_site_terms"] == 3
    assert out["bing_now"]["impressions"] == 290
    assert out["bing_now"]["clicks"] == 17
    assert out["bing_before"]["impressions"] == 180
    assert out["bing_site"]["now"]["impressions"] == 590
    assert out["bing_site"]["now"]["clicks"] == 37
    assert out["weeks"] == ["2026-10-05", "2026-10-12"]
    assert out["bing_series_scope"] == "watchlist"
    assert [w["week"] for w in out["bing_series"]] == ["2026-10-05", "2026-10-12"]
    assert out["bing_series"][0]["clicks"] == 14
    assert [t["term"] for t in out["bing_winners"]] == ["natural sunscreen"]
    assert [t["term"] for t in out["bing_losers"]] == ["mineral spf"]
    by = {t["term"]: t for t in out["terms"]}
    assert by["natural sunscreen"]["bing"]["position_before"] == 18.0
    assert by["natural sunscreen"]["bing"]["move"] == 9.0

    # Empty watchlist client with Bing data
    out_b = get(client, client_b, admin_user).json()
    assert out_b["terms_total"] == 0
    assert out_b["sources"]["has_bing"] is True
    assert out_b["bing_series_scope"] == "site"
    assert out_b["bing_site"]["now"]["impressions"] == 260
    assert [w["week"] for w in out_b["bing_series"]] == ["2026-10-05", "2026-10-12"]


def test_search_visibility_includes_range_annotations(client, db, client_a, admin_user):
    from app.models.annotation import Annotation, AnnotationType

    db.add(
        Annotation(
            client_id=client_a.id,
            date=date(2026, 10, 15),
            annotation_type=AnnotationType.VISIBILITY_CHECK,
            description="Monthly search check: promoted rising terms",
        )
    )
    db.add(
        Annotation(
            client_id=client_a.id,
            date=date(2026, 8, 15),
            annotation_type=AnnotationType.VISIBILITY_CHECK,
            description="Older out-of-range check",
        )
    )
    db.commit()

    out = get(client, client_a, admin_user).json()
    assert len(out["annotations"]) == 1
    assert out["annotations"][0]["type"] == "visibility_check"
    assert out["annotations"][0]["type_label"] == "Visibility check"
    assert out["annotations"][0]["description"] == "Monthly search check: promoted rising terms"


def test_bing_series_does_not_drop_to_zero_after_bing_through(client, db, client_a, admin_user):
    watch(db, client_a, "Sunscreen", "natural sunscreen")
    # GSC has data through week of 2026-10-19 (Monday), while Bing is only through 2026-10-16 (week of 2026-10-12)
    gsc(db, client_a, date(2026, 10, 12), "natural sunscreen", 100, 5.0, clicks=10)
    gsc(db, client_a, date(2026, 10, 19), "natural sunscreen", 120, 4.0, clicks=12)
    db.add(
        FactBingQueryStat(
            client_id=client_a.id,
            week_start=date(2026, 10, 16),
            query="untracked bing query",
            query_key="untracked bing query",
            impressions=200,
            clicks=15,
            avg_impression_position=Decimal("6.0"),
        )
    )
    db.commit()

    out = get(client, client_a, admin_user).json()
    assert out["bing_series_scope"] == "site"
    assert out["weeks"] == ["2026-10-12", "2026-10-19"]
    by_week = {w["week"]: w for w in out["bing_series"]}
    assert by_week["2026-10-12"]["clicks"] == 15
    assert by_week["2026-10-19"]["clicks"] is None
    assert by_week["2026-10-19"]["impressions"] is None
    assert by_week["2026-10-19"]["position"] is None


def test_site_series_include_all_clicks_beyond_watchlist(client, db, client_a, admin_user):
    watch(db, client_a, "Sunscreen", "natural sunscreen")
    # Watchlist term has 2 clicks; untracked query has 40 clicks
    gsc(db, client_a, date(2026, 10, 12), "natural sunscreen", 50, 5.0, clicks=2)
    gsc(db, client_a, date(2026, 10, 12), "untracked gsc query", 500, 3.0, clicks=40)
    db.add(
        FactBingQueryStat(
            client_id=client_a.id,
            week_start=date(2026, 10, 16),
            query="natural sunscreen",
            query_key="natural sunscreen",
            impressions=20,
            clicks=1,
            avg_impression_position=Decimal("8.0"),
        )
    )
    db.add(
        FactBingQueryStat(
            client_id=client_a.id,
            week_start=date(2026, 10, 16),
            query="untracked bing query",
            query_key="untracked bing query",
            impressions=300,
            clicks=25,
            avg_impression_position=Decimal("4.0"),
        )
    )
    db.commit()

    out = get(client, client_a, admin_user).json()
    assert out["series"][0]["clicks"] == 2
    assert out["google_site_series"][0]["clicks"] == 42
    assert out["bing_series"][0]["clicks"] == 1
    assert out["bing_site_series"][0]["clicks"] == 26


def daily(db, client, day, impressions, clicks):
    db.add(FactGscDaily(client_id=client.id, gsc_site_url="sc-domain:shop.example", date=day, impressions=Decimal(impressions), clicks=Decimal(clicks), ctr=Decimal(0), average_position=Decimal(9)))


def bing(db, client, week, query, impressions, clicks, position):
    db.add(FactBingQueryStat(client_id=client.id, week_start=week, query=query, query_key=query, impressions=impressions, clicks=clicks, avg_impression_position=Decimal(str(position))))


def seed_all_search(db, client_a):
    """Five listed Google searches this period, one of them a brand search; two in Bing."""
    watch(db, client_a, "Sunscreen", "natural sunscreen", "tanning oil")
    gsc(db, client_a, date(2026, 10, 6), "natural sunscreen", 200, 4.0, clicks=20)
    gsc(db, client_a, date(2026, 10, 7), "reef safe sunscreen", 300, 8.0, clicks=30)
    gsc(db, client_a, date(2026, 10, 7), "zinc stick", 50, 22.0, clicks=0)
    gsc(db, client_a, date(2026, 10, 8), "barely seen", 4, 1.0, clicks=0)  # too few impressions to count as page one
    gsc(db, client_a, date(2026, 10, 8), f"{client_a.client_name.lower()} reviews", 80, 1.2, clicks=40)
    gsc(db, client_a, date(2026, 9, 10), "reef safe sunscreen", 100, 12.0, clicks=5)
    daily(db, client_a, date(2026, 10, 6), 900, 120)  # the property saw more than the listed searches add up to
    daily(db, client_a, date(2026, 9, 10), 400, 50)
    bing(db, client_a, date(2026, 10, 5), "natural sunscreen", 40, 2, 14.0)
    bing(db, client_a, date(2026, 10, 19), "kids sunscreen", 60, 6, 3.0)
    bing(db, client_a, date(2026, 9, 14), "kids sunscreen", 30, 1, 9.0)
    db.commit()


def test_all_search_counts_every_term_with_site_totals_and_a_brand_split(client, db, client_a, admin_user):
    seed_all_search(db, client_a)
    out = get(client, client_a, admin_user).json()["all_search"]
    g = out["google"]
    assert g["site_totals"] is True
    # Never added to Bing, and each side says what it counts: Bing has no site total.
    assert (g["basis"], out["bing"]["basis"]) == ("site_totals", "listed_searches")
    assert (g["now"]["clicks"], g["now"]["impressions"]) == (120, 900)  # the property's totals, not the listed sum
    assert (g["now"]["listed_clicks"], g["now"]["listed_impressions"]) == (90, 634)
    assert (g["now"]["terms"], g["now"]["page_one"]) == (5, 3)
    assert (g["before"]["clicks"], g["before"]["terms"]) == (50, 1)
    assert (g["brand"]["now"]["terms"], g["brand"]["now"]["clicks"]) == (1, 40)
    assert (g["non_brand"]["now"]["terms"], g["non_brand"]["now"]["clicks"], g["non_brand"]["now"]["page_one"]) == (4, 50, 2)
    b = out["bing"]
    assert (b["now"]["terms"], b["now"]["page_one"], b["now"]["clicks"], b["now"]["impressions"]) == (2, 1, 8, 100)
    assert (b["before"]["clicks"], b["from"], b["to"]) == (1, "2026-10-05", "2026-10-25")
    w = out["watchlist"]
    assert (w["terms"], w["google"]["clicks"], w["google"]["page_one"], w["bing"]["clicks"]) == (2, 20, 1, 2)


def test_all_search_is_not_narrowed_by_a_topic_and_sums_listed_searches_without_site_totals(client, db, client_a, admin_user):
    b = watch(db, client_a, "Sunscreen", "natural sunscreen")
    gsc(db, client_a, date(2026, 10, 6), "natural sunscreen", 200, 4.0, clicks=20)
    gsc(db, client_a, date(2026, 10, 7), "reef safe sunscreen", 300, 8.0, clicks=30)
    db.commit()
    out = get(client, client_a, admin_user, bucket=str(b.id)).json()
    g = out["all_search"]["google"]
    assert g["site_totals"] is False
    assert (g["now"]["clicks"], g["now"]["terms"]) == (50, 2)
    assert out["now"]["clicks"] == 20  # the watchlist part still is


def test_the_terms_behind_a_number(client, db, client_a, admin_user):
    seed_all_search(db, client_a)
    page_one = get(client, client_a, admin_user, "/v2/search-visibility/all-terms", engine="google", metric="page_one", scope="non_brand").json()
    assert [t["query"] for t in page_one["terms"]] == ["reef safe sunscreen", "natural sunscreen"]
    assert [t["watched"] for t in page_one["terms"]] == [False, True]
    brand = get(client, client_a, admin_user, "/v2/search-visibility/all-terms", engine="google", scope="brand").json()
    assert brand["total"] == 1 and brand["terms"][0]["brand"] is True
    bing_terms = get(client, client_a, admin_user, "/v2/search-visibility/all-terms", engine="bing", metric="clicks").json()
    assert [(t["query"], t["clicks"]) for t in bing_terms["terms"]] == [("kids sunscreen", 6), ("natural sunscreen", 2)]
    assert get(client, client_a, admin_user, "/v2/search-visibility/all-terms", engine="yahoo").status_code == 422


def test_the_weekly_site_line_uses_the_property_totals_when_they_exist(client, db, client_a, admin_user):
    seed_all_search(db, client_a)
    out = get(client, client_a, admin_user).json()
    week = next(w for w in out["google_site_series"] if w["week"] == "2026-10-05")
    assert (week["clicks"], week["impressions"]) == (120, 900)


def test_brand_words_come_from_the_name_and_the_site_even_when_the_domain_is_a_full_address(db, client_a):
    from app.decisions.visibility_candidates import brand_keys

    client_a.client_name, client_a.domain, client_a.brand_aliases = "Acme Soap", "https://www.acme-soap.com/", ["Acme"]
    assert brand_keys(client_a) == ["acme", "acme soap"]
