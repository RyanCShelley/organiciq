from datetime import date, datetime, timezone

from app.models.client_focus import ClientFocus
from app.models.config import ClientConversionPage, ClientPageStage
from app.models.crawl import FactCrawlInternalLink
from app.models.decision import KeywordTarget, MonthlyRecord
from app.services import site_health
from app.services.site_health_context import planning_context
from tests.test_site_health import BASE, CRAWL, page


def test_prioritize_declared_pages_before_cap_without_changing_audit(db, client_a, client_b, monkeypatch):
    monkeypatch.setattr(site_health, "BY_PAGE_LIMIT", 1)
    offer = page(db, client_a, "/estimate", desc="")
    archive = page(db, client_a, "/archive", title="", desc="")
    db.add(ClientConversionPage(client_id=client_b.id, normalized_url=archive, label="Other client"))
    db.commit()
    before = site_health.build(db, client_a)
    assert before["by_page"][0]["url"] == archive
    db.add(ClientConversionPage(client_id=client_a.id, normalized_url=offer, label="Book"))
    db.commit()
    after = site_health.build(db, client_a)
    assert before["seo"] == after["seo"]
    assert after["by_page"][0]["url"] == offer
    context = after["by_page"][0]["planning_context"]
    assert context["priority_page"] and context["conversion"]


def test_context_requires_human_priority_and_current_content_link(db, client_a):
    cid = client_a.id
    offer, service, early, unknown = [BASE + path for path in ("/quote", "/repair", "/guide", "/draft")]
    now = datetime.now(timezone.utc)
    db.add_all([
        ClientConversionPage(client_id=cid, normalized_url=offer, label="Book"),
        ClientPageStage(client_id=cid, normalized_url=early, stage="tofu", confirmed_at=now),
        ClientPageStage(client_id=cid, normalized_url=unknown, stage="bofu"),
        KeywordTarget(client_id=cid, keyword="roofing", priority=True, target_url=service, source="confirmed"),
        KeywordTarget(client_id=cid, keyword="testing", priority=True, target_url=unknown, source="suggested"),
        FactCrawlInternalLink(client_id=cid, snapshot_date=CRAWL, from_url=service, to_url=offer),
        FactCrawlInternalLink(client_id=cid, snapshot_date=CRAWL, from_url=early, to_url=offer, is_template=True),
    ])
    db.commit()
    ctx = planning_context(db, cid, CRAWL)
    assert unknown not in ctx
    assert ctx[service]["priority_page"] and not ctx[service]["conversion"]
    assert not ctx[early]["priority_page"]
    assert "found a link" in ctx[service]["next_step"]
    assert "No direct link" in ctx[early]["next_step"]
    assert "No direct link" in planning_context(db, cid, date(2026, 11, 1))[service]["next_step"]


def test_focus_uses_current_work_month_and_respects_human_choice(db, client_a):
    page(db, client_a, "/a")
    db.commit()

    def focus():
        data = site_health.for_month(db, client_a, "2026-10", today=date(2026, 11, 6))
        assert data["planning_month"] == "2026-11"
        return data["planning_focus"]

    assert focus() is None
    db.add(MonthlyRecord(client_id=client_a.id, month="2026-11", constraint_name="traffic",
                         held_since="2026-11", confidence="high", record={}))
    db.commit()
    assert focus() == "traffic"
    db.add(ClientFocus(client_id=client_a.id, month=date(2026, 11, 1), focus="leads"))
    db.commit()
    assert focus() == "leads"
