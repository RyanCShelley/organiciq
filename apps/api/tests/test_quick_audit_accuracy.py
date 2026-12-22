"""A live page and the last site crawl use the same evidence for technical decisions."""
import httpx
import pytest

from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlInternalLink, FactCrawlPageSnapshot
from app.services import page_check
from tests.test_page_check import CRAWL, GOOD, by_key, crawled, site


def check(db, client, path, body, **other):
    base = f"https://{client.domain}"
    transport = site(base, {path: body, **other}, listed=("/compare",))
    return page_check.run(db, client, path, "staff@example.test", transport=transport)


def test_verified_collection_alias_gets_no_metadata_or_sitemap_assignment(db, client_a):
    base = f"https://{client_a.domain}"
    crawled(db, client_a, base, "/compare", title="Acme vs Palo Alto: a comparison",
            desc="How Acme compares with Palo Alto on price, setup and support.")
    db.flush()
    target = db.query(FactCrawlPageSnapshot).filter_by(client_id=client_a.id).one()
    target.canonical_url = base + "/compare"
    db.commit()
    out = check(db, client_a, "/collections/shop/products/compare", GOOD)
    c = by_key(out)
    for key in ("title", "description", "canonical", "sitemap", "indexation"):
        assert c[key]["state"] == "info" and c[key]["fix"] is None
    assert not out["facts"]["indexable"]
    scores = {s["key"]: s["score"] for s in out["scores"]["seo"]["signals"]}
    assert scores["duplicate_titles"] is None and scores["site_files"] == 100

    target.status_code = 404
    db.commit()
    assert by_key(check(db, client_a, "/collections/shop/products/compare", GOOD))["canonical"]["state"] == "problem"


def test_numbered_private_and_self_links_do_not_create_false_matches(db, client_a):
    base = f"https://{client_a.domain}"
    for path in ("/compare", "/compare/page/2", "/cart"):
        crawled(db, client_a, base, path, title="Acme vs Palo Alto: a comparison")
    db.add(FactCrawlInternalLink(client_id=client_a.id, source=CRAWL_SOURCE_FIRST_PARTY,
                                 snapshot_date=CRAWL, from_url=base + "/compare", to_url=base + "/compare",
                                 in_content=True, is_template=False, occurrences=1))
    db.commit()
    c = by_key(check(db, client_a, "/compare", GOOD))
    assert c["title"]["state"] == "clean"
    assert c["inbound"]["value"] == 0


@pytest.mark.parametrize("path", ["/account/login", "/sma-login/", "/category/news"])
def test_noindex_on_utility_and_archive_pages_is_informational(db, client_a, path):
    out = check(db, client_a, path, '<html><head><meta name="robots" content="noindex"></head><body>Utility</body></html>')
    c = by_key(out)
    assert all(c[k]["state"] == "info" for k in ("title", "description", "indexation", "sitemap"))
    scores = {s["key"]: s["score"] for s in out["scores"]["seo"]["signals"]}
    assert scores["indexation"] is None and scores["missing_titles"] is None


@pytest.mark.parametrize(("location", "expected"), [
    ("/gone", "problem"), ("/pricing", "unknown"), ("https://other.example/out", "unknown"),
])
def test_redirects_are_checked_to_destination_or_left_untested(db, client_a, location, expected):
    redirect = httpx.Response(301, headers={"location": location})
    links = by_key(check(db, client_a, "/compare", GOOD, **{"/pricing": redirect}))["links"]
    assert links["state"] == expected
    if expected == "problem":
        assert links["value"] == [f"https://{client_a.domain}/pricing"]
