"""Only site identity evidence should affect the GEO organization check."""

import json

from app.ingestion.crawler.parse import parse_page
from app.services import geo_readiness as geo


def page(*nodes, path="/company"):
    url = "https://business.example" + path
    markup = json.dumps({"@context": "https://schema.org", "@graph": nodes})
    body = f'<html><head><script type="application/ld+json">{markup}</script></head></html>'
    result = geo.Page(url, "Company", "About us", None, None)
    for block in parse_page(url=url, body=body).schema_blocks:
        result.add_markup(block)
    return result


def test_mentioned_nonprofit_does_not_create_an_owner_name_conflict_or_supply_contacts():
    company = {"@type": ["Organization", "ProfessionalService"], "name": "Example", "telephone": "555"}
    about = {"@type": "AboutPage", "mentions": [{"@type": "Organization", "name": "Nonprofit",
                                                "sameAs": "https://profile.example/charity"}]}
    signal = geo._entity([page(company, about)], single=True)
    assert signal["score"] == 100
    assert not signal["detail"]["profile_in_markup"]
    assert not signal["items"]
    assert geo._entity([page(about)], single=True)["score"] == 50


def test_reference_to_mentioned_organization_is_excluded_unless_it_also_publishes():
    org = {"@type": "Organization", "@id": "https://business.example/company#other", "name": "Other",
           "address": {"streetAddress": "One Street"}}
    article = {"@type": "Article", "mentions": {"@id": "#other"}}
    assert geo._entity([page(article, org)], single=True)["score"] == 50
    article["publisher"] = {"@id": "#other"}
    assert geo._entity([page(article, org)], single=True)["score"] == 100


def test_real_conflicting_publishers_still_raise_a_site_issue():
    first = page({"@type": "WebSite", "publisher": {"@type": "Organization", "name": "Example",
                                                   "telephone": "555"}}, path="/")
    second = page({"@type": "Article", "publisher": {"@type": "Organization", "name": "Other"}})
    signal = geo._entity([first, second], single=False)
    assert signal["score"] == 75
    assert [i["problem"] for i in signal["items"]] == ["Organization names differ."]
