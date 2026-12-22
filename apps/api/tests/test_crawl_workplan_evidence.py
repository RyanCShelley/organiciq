"""Reproduce redirect, canonical and noindex cases from the audit benchmark."""

from datetime import date

from app.ingestion.crawler.fetch import CrawledPage, CrawlResult
from app.ingestion.crawler.parse import parse_page
from app.ingestion.crawler.pipeline import _snapshot_rows, _site_issue_rows
from app.models.crawl import FactCrawlPageIssue, FactCrawlPageSnapshot
from app.services import site_health
from tests.test_site_health import BASE, CRAWL, page
from tests.test_site_health_coverage import _checks, _link


def snapshot(path, canonical=None, *, title="Sunscreen", noindex=False):
    url = BASE + path
    body = f'<title>{title}</title><meta name="description" content="Waterproof sunscreen">'
    if canonical:
        body += f'<link rel="canonical" href="{canonical}">'
    if noindex:
        body += '<meta name="robots" content="noindex">'
    return CrawledPage(url, url, 200, None, 0, False, None, parse_page(url=url, body=body))


def test_aliases_and_archive_pages_do_not_create_duplicate_assignments(db, client_a):
    product = "/products/spf"
    alias = "/collections/sun/products/spf"
    result = CrawlResult(pages=[
        snapshot(product, product), snapshot(alias, product), snapshot("/blog/page/2"),
        snapshot("/cart"), snapshot("/author/editor", noindex=True), snapshot("/login", noindex=True),
        snapshot("/service", noindex=True),
    ])
    rows = _snapshot_rows(client_a.id, result, snapshot_date=CRAWL)
    assert rows[0]["indexable"] and not rows[1]["indexable"]
    assert not any(r["title_duplicate"] or r["description_duplicate"] for r in rows)
    db.add_all(FactCrawlPageSnapshot(**r) for r in rows)
    db.commit()
    checks = _checks(site_health.seo_health(db, client_a, CRAWL))
    assert checks["indexation"]["urls"] == [BASE + "/service"]
    assert checks["duplicate_titles"]["total"] == 1
    assert checks["schema"]["urls"] == [BASE + product]


def test_canonical_requires_evidence_and_preserves_distinct_product_duplicates():
    result = CrawlResult(pages=[
        snapshot("/a", "/a"), snapshot("/b", "/b"), snapshot("/alias", "/a"),
        snapshot("/absent", "/missing"), snapshot("/loop", "/chain"), snapshot("/chain", "/loop"),
        snapshot("/excluded", noindex=True), snapshot("/unverified", "/excluded"),
        snapshot("/other", "/a", title="Different product"),
    ])
    rows = _snapshot_rows(None, result, snapshot_date=date.today())
    assert {r["normalized_url"] for r in rows if not r["indexable"]} == {BASE + "/alias", BASE + "/excluded"}
    assert rows[0]["title_duplicate"] and rows[1]["title_duplicate"]
    assert not rows[2]["title_duplicate"] and not rows[2]["description_duplicate"]


def test_redirect_destinations_and_dns_are_attributed_to_source(db, client_a):
    page(db, client_a, "/")
    page(db, client_a, "/gone", status=404)
    for path, target in [("/old", "/hop"), ("/hop", "/gone"), ("/loop", "/loop"), ("/unseen", "/missing")]:
        page(db, client_a, path, status=301, indexable=False, redirects=1)
        db.flush()
        db.query(FactCrawlPageSnapshot).filter_by(normalized_url=BASE + path).one().redirect_url = BASE + target
    for path in ["/", "/old", "/loop", "/unseen", "/dns"]:
        db.add(_link(client_a, path))
    failed = CrawledPage(BASE + "/dns", BASE + "/dns", None, None, 0, False, "UnsafeDestination: host did not resolve", None)
    for issue in _site_issue_rows(client_a.id, CrawlResult(pages=[failed]), snapshot_date=CRAWL):
        db.add(FactCrawlPageIssue(**issue))
    db.commit()
    seo, findings = site_health._seo_with_findings(db, client_a, CRAWL)
    links = _checks(seo)["links"]
    assert (links["discovered"], links["total"], links["unknown"], links["affected"]) == (4, 1, 3, 1)
    assert findings["links"] == {BASE + "/": [BASE + "/old"]}
    views = site_health._build_page_views(seo, findings, {"signals": []}, {})
    source = next(p for p in views["by_page"] if p["url"] == BASE + "/")
    issues = {i["key"]: i for i in source["issues"]}
    assert "/old" in issues["links"]["problem"] and "/gone" in issues["links"]["problem"]
    assert "/dns" in issues["dns"]["problem"]


def test_mistaken_cross_product_canonical_cannot_hide_a_real_duplicate():
    result = CrawlResult(pages=[
        snapshot("/products/spf", "/products/spf"),
        snapshot("/products/stick", "/products/spf"),
    ])
    rows = _snapshot_rows(None, result, snapshot_date=CRAWL)
    assert all(row["indexable"] and row["title_duplicate"] for row in rows)
