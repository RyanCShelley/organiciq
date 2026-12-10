"""Check one page now: a single page read on demand, kept apart from the site crawl."""

from __future__ import annotations

from datetime import date

import httpx

from app.models.crawl import CRAWL_SOURCE_FIRST_PARTY, FactCrawlInternalLink, FactCrawlPageSchema, FactCrawlPageSnapshot
from app.models.gsc import FactGscPage
from app.models.page_check import PageCheck
from app.models.site_health import SiteHealthSnapshot
from app.services import page_check, schema_pages
from tests.conftest import client_header

CRAWL = date(2026, 11, 30)

GOOD = """<html><head><title>Acme vs Palo Alto: a comparison</title>
<meta name="description" content="How Acme compares with Palo Alto on price, setup and support.">
<link rel="canonical" href="{base}/compare/">
<script type="application/ld+json">{{"@context":"https://schema.org","@type":"Article","headline":"Acme vs Palo Alto","dateModified":"2026-12-03"}}</script>
</head><body><main><h1>Acme vs Palo Alto</h1><h2>What does Acme cost?</h2><p>Acme costs less per seat than Palo Alto for teams under fifty people.</p>
<a href="/pricing">Pricing</a></main></body></html>"""
ROBOTS = "User-agent: *\nAllow: /\n\nUser-agent: GPTBot\nDisallow: /\n\nSitemap: {base}/sitemap.xml\n"


def sitemap(*urls: str) -> str:
    return '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"


def site(base: str, pages: dict[str, httpx.Response | str], *, robots: str | None = None, listed: tuple[str, ...] | None = (), dead: tuple[str, ...] = ()):
    """A fake site: `pages` by path, a robots.txt, and a sitemap listing `listed` (None = no sitemap anywhere)."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text=(robots if robots is not None else ROBOTS).format(base=base), headers={"content-type": "text/plain"})
        if path == "/sitemap.xml" and listed is not None:
            return httpx.Response(200, text=sitemap(*(base + p for p in listed)), headers={"content-type": "application/xml"})
        found = pages.get(path)
        if found is None and path == "/pricing" and "/pricing" not in dead:
            return httpx.Response(200, text="<html><head><title>Pricing</title></head><body>Pricing</body></html>", headers={"content-type": "text/html"})
        if found is None:
            return httpx.Response(404, text="<html><body>Not found</body></html>", headers={"content-type": "text/html"})
        if isinstance(found, httpx.Response):
            return found
        return httpx.Response(200, text=found.format(base=base), headers={"content-type": "text/html; charset=utf-8"})

    return httpx.MockTransport(handler)


def crawled(db, client, base, path, *, title="T", desc="D"):
    db.add(FactCrawlPageSnapshot(client_id=client.id, source=CRAWL_SOURCE_FIRST_PARTY, snapshot_date=CRAWL, raw_url=base + path, normalized_url=base + path, indexable=True, status_code=200,
                                 title=title, description=desc, word_count=10))


def by_key(out):
    return {c["key"]: c for c in out["checks"]}


def test_a_page_the_crawl_never_saw_gets_real_readings_and_names_what_is_not_known(db, client_a):
    base = f"https://{client_a.domain}"
    crawled(db, client_a, base, "/")
    db.commit()
    out = page_check.run(db, client_a, f"{base}/compare/", "ryan@sma.test", transport=site(base, {"/compare/": GOOD}, listed=("/", "/pricing")))

    assert out["read"] == {"ok": True, "reason": None} and out["crawl"] == {"date": CRAWL.isoformat(), "has_page": False}
    c = by_key(out)
    assert c["status"]["state"] == "clean" and c["indexation"]["state"] == "clean" and c["canonical"]["state"] == "clean"
    assert c["title"]["state"] == "clean" and c["description"]["state"] == "clean"
    # Read from the live sitemap: two pages listed, this one is not.
    assert c["sitemap"]["state"] == "problem" and "2 pages" in c["sitemap"]["detail"]
    assert c["schema"]["state"] in ("clean", "problem") and "Article" in out["schema"]["present"]
    assert c["faq"]["state"] == "problem" and c["faq"]["value"] == 1
    assert c["crawler"]["state"] == "problem" and c["crawler"]["value"] == ["GPTBot"]
    assert c["updated"]["value"] == "2026-12-03"
    # Links in are only known from the crawl, which did not have the page: unknown, not zero.
    assert c["inbound"]["state"] == "unknown" and c["inbound"]["value"] is None and "30 Nov 2026" in c["inbound"]["detail"]
    assert out["facts"]["word_count"] > 0 and out["facts"]["links_out"] == 1 and out["changes"] == []
    # Nothing is invented for what only time brings.
    waiting = {w["key"]: w for w in out["waiting"]}
    assert waiting["search_console"]["has_data"] is False and waiting["ai_answers"]["has_data"] is False
    assert set(out["counts"]) == {"seo", "geo"}
    # The one page it links to was asked for and answers.
    assert c["links"]["state"] == "clean"

    # Scored on the site audit's weights. SEO loses only the 3 points for a sitemap that does not list the page.
    seo, geo = out["scores"]["seo"], out["scores"]["geo"]
    assert seo["score"] == 97 and seo["grade"] == "A+" and seo["measured_weight"] == 100 and seo["not_measured"] == []
    assert {s["key"]: s["score"] for s in seo["signals"]}["site_files"] == 70
    # GEO stands on the 45 points a page read can measure, and names the rest instead of scoring them.
    g = {s["key"]: s for s in geo["signals"]}
    assert geo["measured_weight"] == 45 and geo["total_weight"] == 100
    assert geo["not_measured"] == ["Citation", "Content depth", "Knowledge graph presence", "Source attribution"]
    assert g["faq"]["score"] == 0 and g["entity"]["score"] == 100 and g["crawler"]["score"] == 80 and g["citation"]["score"] is None and g["citation"]["points"] is None
    assert geo["score"] == round((15 * g["schema"]["score"] + 0 + 10 * 100 + 10 * 80) / 45)
    assert page_check.recent(db, client_a)[0]["seo_score"] == 97

    # Kept apart from the crawl: the crawl still has one page and no month's score was written.
    assert db.query(FactCrawlPageSnapshot).filter(FactCrawlPageSnapshot.client_id == client_a.id).count() == 1
    assert db.query(SiteHealthSnapshot).filter(SiteHealthSnapshot.client_id == client_a.id).count() == 0
    row = db.query(PageCheck).filter(PageCheck.client_id == client_a.id).one()
    assert row.was_read and row.status_code == 200 and row.indexable is True and row.in_sitemap is False and row.title.startswith("Acme vs")


def test_noindex_a_shared_title_and_a_canonical_elsewhere_are_problems(db, client_a):
    base = f"https://{client_a.domain}"
    crawled(db, client_a, base, "/other", title="Same Title")
    db.commit()
    body = '<html><head><title>same title</title><meta name="robots" content="noindex"><link rel="canonical" href="{base}/other"></head><body><p>Hello there.</p></body></html>'
    out = page_check.run(db, client_a, "/new", "a@sma.test", transport=site(base, {"/new": body}, listed=("/new",)))
    c = by_key(out)
    assert c["indexation"]["state"] == "problem" and "noindex" in c["indexation"]["detail"]
    assert c["title"]["state"] == "problem" and f"{base}/other" in c["title"]["detail"]
    assert c["description"]["state"] == "problem" and c["canonical"]["state"] == "problem"
    assert c["sitemap"]["state"] == "clean" and c["schema"]["state"] == "problem"
    assert out["counts"]["seo"] >= 4 and db.query(PageCheck).one().indexable is False


def test_a_host_that_turns_the_reader_away_is_reported_as_not_read_with_no_readings(db, client_a):
    base = f"https://{client_a.domain}"
    captcha = httpx.Response(202, text="<html></html>", headers={"content-type": "text/html", "sg-captcha": "challenge"})
    out = page_check.run(db, client_a, f"{base}/compare", "a@sma.test", transport=site(base, {"/compare": captcha}))
    assert out["read"]["ok"] is False and "SiteGround" in out["read"]["reason"]
    assert out["checks"] == [] and out["facts"] == {} and out["schema"] is None
    row = db.query(PageCheck).one()
    assert row.was_read is False and row.status_code is None and row.indexable is None and row.in_sitemap is None and row.title is None


def test_a_sitemap_that_cannot_be_found_or_read_is_not_confused_with_not_listed(db, client_a):
    base = f"https://{client_a.domain}"
    none = page_check.run(db, client_a, f"{base}/a", "a@sma.test", transport=site(base, {"/a": GOOD}, robots="User-agent: *\nAllow: /\n", listed=None))
    assert by_key(none)["sitemap"]["state"] == "problem" and "No sitemap was found" in by_key(none)["sitemap"]["detail"]
    assert by_key(none)["crawler"]["state"] == "clean"

    def down(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            raise httpx.ConnectError("no route")
        if "sitemap" in request.url.path:
            raise httpx.ConnectError("no route")
        return httpx.Response(200, text=GOOD.format(base=base), headers={"content-type": "text/html"})

    out = page_check.run(db, client_a, f"{base}/a", "a@sma.test", transport=httpx.MockTransport(down))
    assert out["read"]["ok"] is True and by_key(out)["crawler"]["state"] == "unknown"
    assert db.query(PageCheck).count() == 1  # the second check of a page replaces the first


def test_an_updated_page_shows_what_changed_since_the_crawl_and_real_figures_where_held(db, client_a):
    base = f"https://{client_a.domain}"
    crawled(db, client_a, base, "/compare", title="Old title", desc="How Acme compares with Palo Alto on price, setup and support.")
    crawled(db, client_a, base, "/")
    db.add(FactCrawlInternalLink(client_id=client_a.id, source=CRAWL_SOURCE_FIRST_PARTY, snapshot_date=CRAWL, from_url=base + "/", to_url=base + "/compare", in_content=True, is_template=False, occurrences=1))
    db.add(FactGscPage(client_id=client_a.id, date=date(2026, 12, 5), normalized_url=base + "/compare", raw_url=base + "/compare", country="usa", device="DESKTOP", clicks=3, impressions=120, average_position=8.0))
    db.commit()
    out = page_check.run(db, client_a, f"{base}/compare/", "a@sma.test", transport=site(base, {"/compare/": GOOD}, listed=("/compare/",)))
    changed = {c["field"]: c for c in out["changes"]}
    assert out["crawl"]["has_page"] is True and changed["Title"]["was"] == "Old title" and "Meta description" not in changed and "Structured data" in changed
    inbound = by_key(out)["inbound"]
    assert inbound["state"] == "info" and inbound["value"] == 1
    gsc = next(w for w in out["waiting"] if w["key"] == "search_console")
    assert gsc["has_data"] is True and "120" in gsc["detail"] and "3 times" in gsc["detail"]


def test_the_endpoint_checks_stores_lists_and_refuses_other_sites(client, db, client_a, client_b, admin_user, monkeypatch):
    base = f"https://{client_a.domain}"
    monkeypatch.setattr(page_check, "PublicOnlyTransport", lambda: site(base, {"/compare": GOOD}, listed=("/compare",)))
    h = client_header(client_a.id, admin_user.email)

    assert client.get("/v2/site-health/page-check", params={"url": f"{base}/compare"}, headers=h).json() == {"check": None}
    for bad in ("https://elsewhere.example/compare", "ftp://x", f"https://not{client_a.domain}/"):
        r = client.post("/v2/site-health/page-check", json={"url": bad}, headers=h)
        assert r.status_code == 400, bad
    assert db.query(PageCheck).count() == 0

    r = client.post("/v2/site-health/page-check", json={"url": f"{base}/compare"}, headers=h)
    assert r.status_code == 200 and r.json()["read"]["ok"] is True and r.json()["checked_by"] == admin_user.email
    kept = client.get("/v2/site-health/page-check", params={"url": f"{base}/compare/"}, headers=h).json()["check"]
    assert kept["normalized_url"] == f"{base}/compare" and by_key(kept)["sitemap"]["state"] == "clean"
    listed = client.get("/v2/site-health/page-checks", headers=h).json()["checks"]
    assert [c["normalized_url"] for c in listed] == [f"{base}/compare"] and listed[0]["was_read"] is True
    # Another client's checks are its own.
    assert client.get("/v2/site-health/page-checks", headers=client_header(client_b.id, admin_user.email)).json() == {"checks": []}
    assert client.post("/v2/site-health/page-check", json={"url": f"{base}/compare"}).status_code in (401, 403)


def test_a_client_in_a_folder_only_checks_pages_in_its_folder(db, client_a):
    client_a.path_prefix = "/unmanned"
    db.commit()
    base = f"https://{client_a.domain}"
    assert page_check.validate(client_a, f"{base}/unmanned/drones") == f"{base}/unmanned/drones"
    for outside in (f"{base}/", f"{base}/unmanned-sales"):
        try:
            page_check.validate(client_a, outside)
        except page_check.NotThisSite:
            continue
        raise AssertionError(outside)


def test_machine_readability_reads_a_checked_page_the_crawl_has_not_seen(db, client_a):
    base = f"https://{client_a.domain}"
    assert schema_pages.stored_page(db, client_a, f"{base}/compare")["live_check"] is None
    page_check.run(db, client_a, f"{base}/compare", "a@sma.test", transport=site(base, {"/compare": GOOD}))
    stored = schema_pages.stored_page(db, client_a, f"{base}/compare")
    assert stored["in_crawl"] is False and stored["live_check"] is not None and "Article" in stored["audit"]["present"] and stored["snapshot_title"].startswith("Acme vs")
    # Once the crawl has the page, the crawl is what is read.
    crawled(db, client_a, base, "/compare", title="From the crawl")
    db.add(FactCrawlPageSchema(client_id=client_a.id, snapshot_date=CRAWL, normalized_url=base + "/compare", syntax="json_ld", schema_type="Product", raw={"@type": "Product", "name": "x"}))
    db.commit()
    stored = schema_pages.stored_page(db, client_a, f"{base}/compare")
    assert stored["in_crawl"] is True and stored["live_check"] is None and stored["snapshot_title"] == "From the crawl"


def test_an_address_that_redirects_is_not_given_the_readings_of_the_page_it_leads_to(db, client_a):
    base = f"https://{client_a.domain}"
    moved = httpx.Response(301, headers={"location": f"{base}/new-home"})
    out = page_check.run(db, client_a, f"{base}/old", "a@sma.test", transport=site(base, {"/old": moved, "/new-home": GOOD}))
    c = by_key(out)
    assert out["read"]["ok"] is True and c["status"]["state"] == "problem" and f"{base}/new-home" in c["status"]["detail"]
    assert c["content"]["state"] == "unknown" and "title" not in c and "title" not in out["facts"] and out["schema"] is None
    row = db.query(PageCheck).one()
    assert row.status_code == 301 and row.title is None and row.indexable is None
    assert out["scores"]["seo"] is None and out["scores"]["geo"] is None and "redirects" in out["scores"]["why_not"]


def test_a_link_to_a_broken_page_is_found_and_costs_the_links_signal(db, client_a):
    base = f"https://{client_a.domain}"
    out = page_check.run(db, client_a, f"{base}/compare/", "a@sma.test", transport=site(base, {"/compare/": GOOD}, listed=("/compare/",), dead=("/pricing",)))
    link = by_key(out)["links"]
    assert link["state"] == "problem" and link["value"] == [f"{base}/pricing"] and out["counts"]["seo"] >= 1
    signals = {s["key"]: s for s in out["scores"]["seo"]["signals"]}
    # One of one link is broken: the whole 15 points go. With no crawl there is nothing to compare the title with, so that is not scored.
    assert signals["links"]["score"] == 0 and signals["links"]["points"] == 0
    assert signals["duplicate_titles"]["score"] is None and out["scores"]["seo"]["measured_weight"] == 88
    assert out["scores"]["seo"]["score"] == round(100 * (88 - 15) / 88)


def test_a_link_the_host_refuses_is_left_untested_not_called_broken(db, client_a):
    base = f"https://{client_a.domain}"
    out = page_check.run(db, client_a, f"{base}/compare/", "a@sma.test", transport=site(base, {"/compare/": GOOD, "/pricing": httpx.Response(403)}, listed=("/compare/",)))
    assert by_key(out)["links"]["state"] == "unknown"
    seo = out["scores"]["seo"]
    assert {s["key"]: s["score"] for s in seo["signals"]}["links"] is None and "Internal links to broken pages" in seo["not_measured"]


def test_a_page_that_was_not_read_or_is_broken_has_no_score(db, client_a):
    base = f"https://{client_a.domain}"
    gone = page_check.run(db, client_a, f"{base}/gone", "a@sma.test", transport=site(base, {}))
    assert gone["scores"]["seo"] is None and "broken" in gone["scores"]["why_not"]
    blocked = page_check.run(db, client_a, f"{base}/x", "a@sma.test", transport=site(base, {"/x": GOOD}, robots="User-agent: *\nDisallow: /\n"))
    assert blocked["read"]["ok"] is False and blocked["scores"]["geo"] is None and "not read" in blocked["scores"]["why_not"]
