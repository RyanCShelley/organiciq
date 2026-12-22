"""HTTP evidence and link attribution for formerly conflated crawl URLs."""

import asyncio

import httpx

from app.ingestion.crawler import fetch
from app.ingestion.crawler.identity import crawl_key, request_key


ROOT = "https://example.org"


def crawl(monkeypatch, routes, *, limit=30, sitemap=()):
    def serve(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/map.xml":
            items = "".join(f"<url><loc>{ROOT}{path}</loc></url>" for path in sitemap or ["/"])
            return httpx.Response(200, text=f"<urlset>{items}</urlset>")
        value = routes[str(request.url)]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return httpx.Response(value)
        if isinstance(value, tuple):
            return httpx.Response(value[0], headers={"location": value[1]})
        return httpx.Response(200, text=f"<html>{value}</html>", headers={"content-type": "text/html"})

    monkeypatch.setattr(fetch, "PublicOnlyTransport", lambda **kwargs: httpx.MockTransport(serve))
    monkeypatch.setattr(fetch, "DEFAULT_CRAWL_DELAY", 0)
    result = asyncio.run(fetch.crawl_site(ROOT, page_limit=limit, sitemap_url=ROOT + "/map.xml"))
    pages = {p.normalized_url: p for p in result.pages}
    assert len(pages) == len(result.pages)
    return result, pages


def test_slash_redirects_keep_http_evidence_and_map_canonicals_and_graph(monkeypatch):
    result, pages = crawl(monkeypatch, {
        ROOT + "/": '<a href="/tool/">old</a><a href="/tool">new</a><a href="/guide">guide</a>',
        ROOT + "/tool/": (301, "/tool"),
        ROOT + "/tool": "<title>Tool</title>",
        ROOT + "/guide": (301, "/guide/"),
        ROOT + "/guide/": '<link rel="canonical" href="/guide/"><title>Guide</title>',
        ROOT + "/solo/": '<link rel="canonical" href="/solo/"><title>Solo</title>',
    }, sitemap=["/tool/", "/tool", "/guide/", "/solo/"])
    assert pages[ROOT + "/tool/"].status_code == 301
    assert pages[ROOT + "/tool"].status_code == 200
    assert pages[ROOT + "/guide"].redirect_url == ROOT + "/guide/"
    assert pages[ROOT + "/guide"].status_code == 301
    assert pages[ROOT + "/guide/"].parsed.canonical_url == ROOT + "/guide/"
    assert pages[ROOT + "/guide/"].indexable
    assert pages[ROOT + "/solo"].parsed.canonical_url == ROOT + "/solo"
    assert pages[ROOT + "/solo"].raw_url == ROOT + "/solo/"
    assert all(p.in_sitemap == (url in result.sitemap_urls) for url, p in pages.items())
    assert set(result.sitemap_urls) == {ROOT + path for path in ["/tool/", "/tool", "/guide/", "/solo"]}
    assert {link.to_url for link in result.links} == {ROOT + name for name in ["/tool/", "/tool", "/guide"]}
    assert pages[ROOT + "/tool/"].inbound_internal_links == pages[ROOT + "/tool"].inbound_internal_links == 1


def test_tracking_and_self_references_do_not_create_inbound_pages(monkeypatch):
    assert request_key(ROOT + "/X/?__hstc=abc&item=1&__hsfp=99&__hssc=2&item=2#section") == ROOT + "/X/?item=1&item=2"
    assert crawl_key(ROOT + "/X/?__hsscTracking=4&__HSTC=test") == ROOT + "/X?__hsscTracking=4"
    result, pages = crawl(monkeypatch, {
        ROOT + "/": '<a href="/?__hssc=ad">same</a><a href="/item?color=gold">one</a>'
                    '<a href="/item?color=gold&amp;__hsfp=2">two</a>',
        ROOT + "/item?color=gold": "<title>Product</title>",
        ROOT + "/privacy/": '<a href="/privacy/#top">top</a><a href="/privacy/?__hstc=x">self</a>',
    }, sitemap=["/privacy/"])
    assert len(pages) == 3
    assert pages[ROOT + "/privacy"].inbound_internal_links == 0
    assert pages[ROOT + "/privacy"].inbound_editorial_links == 0
    assert len(result.links) == 1
    assert result.links[0].occurrences == 2
    assert pages[ROOT + "/item?color=gold"].inbound_internal_links == 1


def test_http_and_slash_hops_point_to_the_real_error_and_dns_stays_unknown(monkeypatch):
    result, pages = crawl(monkeypatch, {
        ROOT + "/": '<a href="http://example.org/blog/">bad</a><a href="https://old.example.org/">unknown</a>',
        "http://example.org/blog/": (301, ROOT + "/blog/"),
        ROOT + "/blog/": (301, ROOT + "/blog"),
        ROOT + "/blog": 404,
        "https://old.example.org/": httpx.ConnectError("old.example.org did not resolve"),
    })
    source = pages["http://example.org/blog"]
    assert source.status_code == 301 and source.redirect_count == 2
    assert source.redirect_url == ROOT + "/blog/"
    assert pages[ROOT + "/blog/"].redirect_url == ROOT + "/blog"
    assert pages[ROOT + "/blog"].status_code == 404
    failed = pages["https://old.example.org/"]
    assert failed.status_code is None and "did not resolve" in failed.fetch_error
    assert {edge.to_url for edge in result.links} == {source.normalized_url, failed.normalized_url}


def test_limit_does_not_award_a_sibling_slash_response_to_an_unchecked_link(monkeypatch):
    result, pages = crawl(monkeypatch, {
        ROOT + "/": '<a href="/test/">one</a><a href="/test">two</a>',
        ROOT + "/test/": "<title>OK</title>",
    }, limit=2)
    assert result.hit_page_limit
    assert ROOT + "/test/" in pages
    assert ROOT + "/test" not in pages
    assert {edge.to_url for edge in result.links} == {ROOT + "/test", ROOT + "/test/"}


def test_unchecked_canonical_does_not_inherit_a_slash_sibling(monkeypatch):
    _, pages = crawl(monkeypatch, {
        ROOT + "/": '<a href="/preferred/">a</a><a href="/alternate">b</a>',
        ROOT + "/preferred/": '<link rel="canonical" href="/preferred/"><title>A</title>',
        ROOT + "/alternate": '<link rel="canonical" href="/preferred"><title>A</title>',
    })
    assert pages[ROOT + "/alternate"].parsed.canonical_url == ROOT + "/preferred"
    assert ROOT + "/preferred" not in pages
    assert pages[ROOT + "/preferred/"].parsed.canonical_url == ROOT + "/preferred/"
