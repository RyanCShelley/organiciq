"""Terms worth watching instead: the numbers pick the candidates, the model only words and sorts them."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.llm_visibility import platforms
from app.models.bing_stats import FactBingQueryStat
from app.models.gsc import FactGscQueryPage
from app.models.watch_suggestion import WatchSuggestion
from app.models.watchlist import WatchlistBucket, WatchlistKeyword
from tests.conftest import client_header

BASE = "/v2/search-visibility/suggestions"
DAY = date(2026, 10, 20)
OLD = datetime.now(timezone.utc) - timedelta(days=200)


def gsc(db, client, query, impressions, position, clicks=1, day=DAY):
    url = "https://shop.example/spf"
    db.add(FactGscQueryPage(client_id=client.id, date=day, query=query, raw_url=url, normalized_url=url, country="usa", device="DESKTOP",
                            impressions=Decimal(impressions), clicks=Decimal(clicks), ctr=Decimal(0), average_position=Decimal(position)))


def watch(db, client, name, *terms, created=OLD):
    b = WatchlistBucket(client_id=client.id, name=name, name_key=name.lower(), sort_order=0)
    db.add(b)
    db.flush()
    for t in terms:
        db.add(WatchlistKeyword(client_id=client.id, bucket_id=b.id, keyword=t, keyword_key=t.lower(), created_at=created))
    db.commit()
    return b


def seed(db, client_a):
    watch(db, client_a, "Sunscreen", "natural sunscreen", "sunblock lotion organic")
    gsc(db, client_a, "natural sunscreen", 200, 4.0, clicks=20)  # watched and showing
    gsc(db, client_a, "reef safe sunscreen", 400, 8.4, clicks=30)
    gsc(db, client_a, "mineral sunscreen for kids", 150, 12.0, clicks=4)
    gsc(db, client_a, f"{client_a.client_name.lower()} login", 900, 1.0, clicks=300)  # a brand search is never offered
    db.add(FactBingQueryStat(client_id=client_a.id, week_start=date(2026, 10, 12), query="zinc sunscreen stick", query_key="zinc sunscreen stick", impressions=60, clicks=5, avg_impression_position=Decimal("6.0")))
    db.commit()


def fake_model(monkeypatch, payload):
    monkeypatch.setattr(platforms, "api_key", lambda p: "k" if p == "anthropic" else "")
    seen = {}

    def ask(platform, prompt, reading=None):
        seen["prompt"] = prompt
        if isinstance(payload, Exception):
            raise payload
        return platforms.PlatformAnswer(text=json.dumps(payload))

    monkeypatch.setattr(platforms, "ask", ask)
    return seen


@pytest.fixture
def no_model(monkeypatch):
    monkeypatch.setattr(platforms, "api_key", lambda p: "")


def headers(client_a, admin_user):
    return client_header(client_a.id, admin_user.email)


def number_of(prompt, query):
    return int(next(line for line in prompt.splitlines() if f'"{query}"' in line).split(".")[0])


def test_reading_never_asks_the_model_and_says_the_list_is_due(client, db, client_a, admin_user, monkeypatch):
    seen = fake_model(monkeypatch, {"picks": []})
    seed(db, client_a)
    out = client.get(BASE, headers=headers(client_a, admin_user)).json()
    assert out["suggestions"] == [] and out["stale"] is True and out["generated_at"] is None and out["ai_available"] is True
    assert seen == {}


def test_without_a_model_the_biggest_unwatched_searches_are_kept_with_the_numbers_reason(client, db, client_a, admin_user, no_model):
    seed(db, client_a)
    out = client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user)).json()
    terms = [s["term"] for s in out["suggestions"]]
    assert terms == ["reef safe sunscreen", "mineral sunscreen for kids", "zinc sunscreen stick"]
    assert out["stale"] is False and out["ai_available"] is False
    first, bing_only = out["suggestions"][0], out["suggestions"][2]
    assert first["written_by"] == "numbers" and first["swap"] is None and first["topic"] is None
    assert first["google"] == {"impressions": 400, "clicks": 30, "position": 8.4}
    assert bing_only["google"] is None and bing_only["bing"] == {"impressions": 60, "clicks": 5, "position": 6.0}


def test_the_model_words_and_sorts_but_cannot_add_a_search_or_a_figure(client, db, client_a, admin_user, monkeypatch):
    seed(db, client_a)
    seen = fake_model(monkeypatch, {"picks": []})
    client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user))  # to learn the numbering
    reef, kids = number_of(seen["prompt"], "reef safe sunscreen"), number_of(seen["prompt"], "mineral sunscreen for kids")
    assert "sunblock lotion organic" in seen["prompt"].split("no impressions")[1]  # offered as replaceable
    assert "natural sunscreen" not in seen["prompt"].split("no impressions")[1]
    fake_model(monkeypatch, {"picks": [
        {"n": reef, "reason": "Buyers comparing reef-safe formulas land here.", "topic": "sunscreen", "replace": "Sunblock Lotion Organic"},
        {"n": kids, "reason": "It gets 99999 searches a month.", "topic": "Made-up topic", "replace": "not a watched term"},
        {"n": 77, "reason": "An invented search.", "topic": None, "replace": None},
        {"n": reef, "reason": "The same pick twice.", "topic": None, "replace": None},
    ]})
    out = client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user)).json()
    by_term = {s["term"]: s for s in out["suggestions"]}
    assert set(by_term) == {"reef safe sunscreen", "mineral sunscreen for kids"}
    reef_row, kids_row = by_term["reef safe sunscreen"], by_term["mineral sunscreen for kids"]
    assert reef_row["reason"] == "Buyers comparing reef-safe formulas land here." and reef_row["written_by"] == "ai"
    assert reef_row["topic"] == "Sunscreen" and reef_row["swap"]["term"] == "sunblock lotion organic"
    assert kids_row["written_by"] == "numbers" and "99999" not in kids_row["reason"]  # a figure it was not given
    assert kids_row["topic"] is None and kids_row["swap"] is None


def test_a_model_that_fails_falls_back_to_the_numbers(client, db, client_a, admin_user, monkeypatch):
    seed(db, client_a)
    fake_model(monkeypatch, platforms.PlatformError("down"))
    out = client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user)).json()
    assert len(out["suggestions"]) == 3 and all(s["written_by"] == "numbers" for s in out["suggestions"])


def test_a_newly_added_term_is_never_offered_for_replacement(client, db, client_a, admin_user, monkeypatch):
    watch(db, client_a, "Sunscreen", "brand new goal term", created=datetime.now(timezone.utc))
    gsc(db, client_a, "reef safe sunscreen", 400, 8.4, clicks=30)
    db.commit()
    seen = fake_model(monkeypatch, {"picks": []})
    client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user))
    assert "brand new goal term" not in seen["prompt"].split("no impressions")[1]


def test_add_swap_and_skip(client, db, client_a, admin_user, monkeypatch):
    seed(db, client_a)
    seen = fake_model(monkeypatch, {"picks": []})
    client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user))
    reef = number_of(seen["prompt"], "reef safe sunscreen")
    fake_model(monkeypatch, {"picks": [
        {"n": reef, "reason": "Close to what the shop sells.", "topic": "Sunscreen", "replace": "sunblock lotion organic"},
        {"n": number_of(seen["prompt"], "mineral sunscreen for kids"), "reason": "Parents ask this.", "topic": None, "replace": None},
        {"n": number_of(seen["prompt"], "zinc sunscreen stick"), "reason": "Shows in Bing.", "topic": None, "replace": None},
    ]})
    rows = {s["term"]: s for s in client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user)).json()["suggestions"]}

    def decide(term, action):
        return client.post(f"{BASE}/{rows[term]['id']}", json={"action": action}, headers=headers(client_a, admin_user))

    assert decide("mineral sunscreen for kids", "swap").status_code == 409  # nothing was paired with it
    out = decide("reef safe sunscreen", "swap").json()
    watched = {k.keyword for k in db.query(WatchlistKeyword).filter(WatchlistKeyword.client_id == client_a.id)}
    assert watched == {"natural sunscreen", "reef safe sunscreen"}  # the dead term gave up its place
    assert [s["term"] for s in out["suggestions"]] == ["mineral sunscreen for kids", "zinc sunscreen stick"]
    decide("mineral sunscreen for kids", "add")
    out = decide("zinc sunscreen stick", "skip").json()
    assert out["suggestions"] == [] and out["skipped"] == 1
    assert decide("zinc sunscreen stick", "add").status_code == 404  # already decided
    db.expire_all()
    statuses = {r.term: r.status for r in db.query(WatchSuggestion).filter(WatchSuggestion.client_id == client_a.id)}
    assert statuses == {"reef safe sunscreen": "swapped", "mineral sunscreen for kids": "added", "zinc sunscreen stick": "skipped"}
    # A skipped search is not offered again, and nothing already watched comes back.
    monkeypatch.setattr(platforms, "api_key", lambda p: "")
    assert client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user)).json()["suggestions"] == []


def test_another_clients_suggestion_cannot_be_decided(client, db, client_a, client_b, admin_user, no_model):
    seed(db, client_a)
    row = client.post(f"{BASE}/refresh", headers=headers(client_a, admin_user)).json()["suggestions"][0]
    res = client.post(f"{BASE}/{row['id']}", json={"action": "add"}, headers=client_header(client_b.id, admin_user.email))
    assert res.status_code == 404
