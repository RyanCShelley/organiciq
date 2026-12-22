"""Scoring and comparisons must distinguish missing observations from successful checks."""

from datetime import date

from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlInternalLink, FactCrawlPageSnapshot
from app.services import site_health as sh
from tests.test_site_health import BASE, CRAWL, page


def _link(client, path):
    return FactCrawlInternalLink(
        client_id=client.id, source=CRAWL_SOURCE_FIRST_PARTY, snapshot_date=CRAWL,
        from_url=BASE + "/", to_url=BASE + path, in_content=True, is_template=False, occurrences=1,
    )


def _checks(seo):
    return {c["key"]: c for c in seo["checks"]}


def test_unchecked_links_cannot_inflate_scores(db, client_a):
    page(db, client_a, "/")
    for i in range(10):
        page(db, client_a, f"/{i}", status=404 if i == 0 else 200)
        db.add(_link(client_a, f"/{i}"))
    db.commit()
    before = sh.seo_health(db, client_a, CRAWL)
    db.add_all(_link(client_a, f"/{i}") for i in range(10, 100))
    page(db, client_a, "/10", status=None)
    page(db, client_a, "/11", status=403)
    db.commit()
    after = sh.seo_health(db, client_a, CRAWL)
    links = _checks(after)["links"]
    assert links["total"] == 10 and links["discovered"] == 100 and links["unknown"] == 90
    assert links["score"] == _checks(before)["links"]["score"] == 0
    assert after["checked_pages"] == 11 and after["pages"] == 13 and after["partial"]
    assert after["score"] == before["score"]


def test_no_link_evidence_omits_link_weight(db, client_a):
    page(db, client_a, "/")
    db.add(_link(client_a, "/skipped"))
    db.commit()
    score = sh.seo_health(db, client_a, CRAWL)
    link = _checks(score)["links"]
    assert link["score"] is None and not link["measured"]
    assert score["measured_weight"] == 85
    # Only the 10-point structured data check fails.
    assert score["score"] == round(100 * 75 / 85)


def test_comparisons_require_an_observed_fix_beyond_display_cap(db, client_a, monkeypatch):
    monkeypatch.setattr(sh, "URLS_KEPT", 1)
    for path in ("/dropped", "/unread", "/still-missing", "/repaired"):
        page(db, client_a, path, title="")
    db.commit()
    october = sh.record(db, client_a)
    assert len(_checks(october.payload["seo"])["missing_titles"]["urls"]) == 1
    assert len(sh._issue_sets(october.payload)["missing_titles"]) == 4
    db.query(FactCrawlPageSnapshot).filter_by(client_id=client_a.id).delete()
    today = date(2026, 11, 5)
    page(db, client_a, "/unread", snap=today, status=None)
    page(db, client_a, "/repaired", snap=today)
    page(db, client_a, "/still-missing", snap=today, title="")
    page(db, client_a, "/new", snap=today, title="")
    db.commit()
    november = sh.for_month(db, client_a, "2026-11", today=today)
    changes = next(c for c in november["changes"] if c["key"] == "missing_titles")
    assert changes["new"] == [BASE + "/new"]
    assert changes["fixed"] == [BASE + "/repaired"]
    assert "_comparison" not in november


def test_incomplete_geo_lists_are_not_compared():
    signal = {"key": "schema", "measured": True, "affected": 2, "items": [{"url": BASE, "text": "Missing"}]}
    assert sh._issue_sets({"geo": {"signals": [signal]}}) == {}


def test_unreadable_and_soft_404_pages_are_not_missing_metadata(db, client_a):
    page(db, client_a, "/unparsed", title=None, desc=None)
    page(db, client_a, "/soft", title="", desc="", soft=True)
    page(db, client_a, "/read", title="", desc="")
    db.commit()
    checks = _checks(sh.seo_health(db, client_a, CRAWL))
    assert checks["missing_titles"]["urls"] == [BASE + "/read"]
    assert checks["missing_descriptions"]["total"] == 1
    assert checks["errors"]["urls"] == [BASE + "/soft"]
