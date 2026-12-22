"""End-to-end HTTP fixtures for crawler evidence, without a network or database."""
import asyncio
from datetime import date

import httpx

from app.ingestion.crawler import fetch, pipeline
from app.ingestion.crawler.identity import crawl_key


def crawl(monkeypatch, handler, limit=10):
    monkeypatch.setattr(fetch, "PublicOnlyTransport", lambda **kwargs: httpx.MockTransport(handler))
    monkeypatch.setattr(fetch, "DEFAULT_CRAWL_DELAY", 0)
    return asyncio.run(fetch.crawl_site("example.org", page_limit=limit, sitemap_url="https://example.org/map.xml"))


def html(text):
    return httpx.Response(200, text=f"<html><body>{text}</body></html>", headers={"content-type": "text/html"})


def test_case_query_and_request_spelling_survive_sitemap_and_links(monkeypatch):
    seen = []

    def site(request):
        url = request.url
        if url.path == "/robots.txt":
            return httpx.Response(404)
        if url.path == "/map.xml":
            return httpx.Response(200, text="""<urlset>
              <url><loc>https://www.example.org/Product/?id=1</loc></url>
              <url><loc>https://example.org/product?id=1</loc></url>
              <url><loc>https://example.org/product?id=1&amp;utm_source=ads</loc></url>
            </urlset>""")
        if url.path == "/":
            return html('<a href="/Product?id=1">one</a><a href="/product?id=2">two</a>'
                        '<a href="/product?gclid=a&amp;id=2">two</a>')
        seen.append(str(url))
        return html("<title>Product</title>")

    result = crawl(monkeypatch, site)
    assert sorted(seen) == sorted(["https://www.example.org/Product/?id=1",
                                   "https://example.org/product?id=1", "https://example.org/product?id=2"])
    pages = {p.normalized_url: p for p in result.pages}
    assert len(pages) == 4
    assert pages["https://example.org/Product?id=1"].in_sitemap
    assert pages["https://example.org/Product?id=1"].inbound_internal_links == 1
    assert pages["https://example.org/product?id=2"].inbound_internal_links == 1
    assert len(result.links) == 2
    assert crawl_key("example.org/Product?id=1") == "https://example.org/Product?id=1"
    assert crawl_key("https://example.org/path?a=1&a=%2f&UTM_medium=ads#fragment") == "https://example.org/path?a=1&a=%2f"


def test_robots_per_origin_path_redirect_and_unknown(monkeypatch):
    seen = []

    def site(request):
        url = request.url
        seen.append(str(url))
        if url.path == "/robots.txt":
            if url.host == "docs.example.org":
                return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
            if url.host == "blog.example.org":
                return httpx.Response(503)
            return httpx.Response(200, text="User-agent: OAI-SearchBot\nDisallow: /article\n\nUser-agent: GPTBot\nDisallow: /")
        if url.path == "/map.xml":
            return httpx.Response(200, text="<urlset><url><loc>https://example.org/article</loc></url></urlset>")
        if str(url) == "https://example.org/":
            return html('<a href="https://docs.example.org/article">A</a><a href="/old">B</a>'
                        '<a href="https://blog.example.org/">C</a>')
        if url.path == "/old":
            return httpx.Response(301, headers={"location": "https://docs.example.org/private"})
        return html("article")

    result = crawl(monkeypatch, site)
    assert seen.count("https://docs.example.org/robots.txt") == 1
    assert "https://docs.example.org/private" not in seen
    assert result.search_blocked == {"https://example.org/article": ["OAI-SearchBot"]}
    issues = pipeline._site_issue_rows(None, result, snapshot_date=date.today())
    evidence = next(i["raw"] for i in issues if i["issue_code"] == "ai_search_access")
    assert evidence["unknown"] == ["https://blog.example.org/"]
    assert evidence["blocked"] == result.search_blocked


def test_limit_is_exact_and_unvisited_links_stay_unknown(monkeypatch):
    def site(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/map.xml":
            return httpx.Response(200, text="<urlset><url><loc>https://example.org/first</loc></url></urlset>")
        return html('<a href="/other">other</a>')

    result = crawl(monkeypatch, site, limit=1)
    assert result.hit_page_limit and len(result.pages) == 1
    assert [e.to_url for e in result.links] == ["https://example.org/other"]


def test_unreadable_markup_and_crawler_specific_indexation(monkeypatch):
    def site(request):
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        if path == "/map.xml":
            return httpx.Response(200, text="<urlset><url><loc>https://example.org/empty</loc></url></urlset>")
        if path == "/empty":
            return httpx.Response(200, headers={"content-type": "text/html"})
        if path == "/google":
            return html('<meta name="GOOGLEBOT" content="noindex">')
        if path == "/soft":
            return html('<h1>404 Page not found</h1>')
        return httpx.Response(200, headers={"content-type": "text/html", "x-robots-tag": "otherbot: noindex"},
                              text='<a href="/google">google</a><a href="/soft">soft</a>')

    result = crawl(monkeypatch, site)
    pages = {p.normalized_url.rsplit("/", 1)[1]: p for p in result.pages}
    assert pages[""].indexable
    assert not pages["google"].indexable and not pages["soft"].indexable
    assert not pages["empty"].indexable and pages["empty"].status_code is None
    rows = pipeline._snapshot_rows(None, result, snapshot_date=date.today())
    assert next(row for row in rows if row["normalized_url"].endswith("/empty"))["title"] is None
