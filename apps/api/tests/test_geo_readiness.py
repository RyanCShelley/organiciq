"""The crawler and a quick audit use the same parsed technical evidence."""

from app.ingestion.crawler.parse import parse_page
from app.services import geo_readiness as geo


def _page(markup: str, path: str = "/blog/story") -> geo.Page:
    url = "https://shop.example" + path
    page = geo.Page(url, "Story", "Details", [{"heading": "Facts", "first_paragraph": "First."}], True)
    html = f'<html><head><script type="application/ld+json">{markup}</script></head><body>hello</body></html>'
    for block in parse_page(url=url, body=html).schema_blocks:
        page.add_markup(block)
    return page


def _scores(page: geo.Page) -> dict:
    return {s["key"]: s for s in geo._signals([page], {page.url: []})}


def test_parsed_entity_beats_invalid_json_even_if_the_same_words_appear():
    markup = """{"@context":"https://schema.org","@graph":[
        {"@type":"Organization","name":"Shop","telephone":"555","address":{"streetAddress":"Main"}},
        {"@type":"Article","author":{"@type":"Person","name":"Author"}},
        {"@type":"WebPage"}
    ]}"""
    page = _page(markup)
    assert len(page.blocks) == 1
    valid = _scores(page)
    invalid = _scores(_page(markup[:-1]))
    assert valid["entity"]["detail"]["phone_in_markup"] and valid["entity"]["detail"]["address_in_markup"]
    assert not invalid["entity"]["detail"]["phone_in_markup"] and not invalid["entity"]["detail"]["address_in_markup"]
    assert valid["entity"]["score"] == 100 > invalid["entity"]["score"]
    assert valid["schema"]["score"] > invalid["schema"]["score"] == 0
    assert valid["trust"]["score"] == 100 and invalid["trust"]["score"] == 0
    assert set(valid) == set(geo.WEIGHTS) and sum(geo.WEIGHTS.values()) == 100


def test_permissions_distinguish_search_from_training_and_unknown():
    result = geo._access({"a": ["GPTBot", "CCBot"], "b": ["OAI-SearchBot"], "c": None})
    assert result["score"] == 75 and result["detail"]["unknown"] == 1
    assert result["detail"]["blocked"] == ["OAI-SearchBot"]
    assert [item["url"] for item in result["items"]] == ["b"]
    assert geo._access({"a": None})["score"] is None


def test_unknown_evidence_and_non_editorial_pages_are_excluded():
    page = _page('{"@type":"Organization","url":"https://other.example","name":"Other","telephone":"555"}', "/")
    page.sections = page.linked = None
    signals = _scores(page)
    assert signals["entity"]["score"] == 50
    for key in ("trust", "links", "extractability"):
        assert signals[key]["score"] is None and not signals[key]["items"]


def test_quick_read_keeps_distinct_products_and_checks_robots_per_origin():
    import asyncio

    import httpx

    from app.services import page_check

    seen = []

    def site(request):
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            if request.url.host == "support.shop.example":
                return httpx.Response(200, text="User-agent: *\nDisallow: /private")
            return httpx.Response(200, text="User-agent: OAI-SearchBot\nDisallow: /Product\n\nUser-agent: GPTBot\nDisallow: /")
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text="<urlset><url><loc>https://shop.example/Product?id=2</loc></url></urlset>")
        return httpx.Response(200, headers={"content-type": "text/html"}, text="""
          <html><body>
          <a href="/Product?id=2">Another product</a>
          <a href="/Product?id=2&amp;utm_source=ignored">Same product</a>
          <a href="https://support.shop.example/private">Private</a>
          </body></html>""")

    read = asyncio.run(page_check._read(
        "https://shop.example/Product?id=1", sitemap_url="https://shop.example/sitemap.xml",
        path_prefix=None, transport=httpx.MockTransport(site),
    ))
    assert read["sitemap"] == "not_listed"
    assert read["links"] == {"found": 2, "tested": 1, "broken": []}
    assert read["ai_blocked"] == ["OAI-SearchBot"]
    assert "https://shop.example/Product?id=2" in seen
    assert "https://support.shop.example/private" not in seen
