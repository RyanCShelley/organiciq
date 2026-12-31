from decimal import Decimal

import pytest

from app.core.settings import get_settings
from app.models.client import ClientGroup
from app.models.config import OrganicChannel
from app.models.integration import Integration, IntegrationProvider
from app.models.job import SyncJob
from app.models.user import User, UserRole
from app.models.workspace import WorkspaceTurn
from app.services import workspace_chat
from tests.conftest import _make_client, auth_header
from tests.test_pilot_lead_measurement import AS_OF, PREVIOUS_START, _traffic, _job, pilot_site
from tests.test_workspace_metrics import _google

BASE = "/v2/workspace"


@pytest.fixture
def owner(admin_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "workspace_owner_id", str(admin_user.id))
    monkeypatch.setattr(get_settings(), "workspace_multiple_clients", False)
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "")
    return auth_header(admin_user.email)


def test_closed_by_default_and_rejects_another_admin(client, db, client_a, admin_user, monkeypatch):
    assert client.get(BASE).status_code == 401
    assert client.get(BASE, headers=auth_header(admin_user.email)).status_code == 403
    other = User(email="other@example.com", name="Other", role=UserRole.SMA_ADMIN)
    db.add(other)
    db.commit()
    monkeypatch.setattr(get_settings(), "workspace_owner_id", str(admin_user.id))
    path = f"{BASE}/{client_a.id}"
    for verb, suffix in [("GET", ""), ("GET", "/eligible"), ("POST", f"/{client_a.id}/activate")]:
        assert client.request(verb, BASE + suffix, headers=auth_header(other.email)).status_code == 403
    for action in ("check", "preview", "confirm", "chat"):
        assert client.post(path + "/" + action, headers=auth_header(other.email), json={}).status_code == 403


def test_owner_switching_and_inactive_clients(client, db, owner, client_a, client_b, tier, monkeypatch):
    group = ClientGroup(name="Related", slug="related")
    db.add(group)
    db.flush()
    client_a.group_id = client_b.group_id = group.id
    sites = [client_a, client_b, _make_client(db, tier, "Third")]
    assert client.get(BASE, headers=owner).json()["clients"] == []
    for i, site in enumerate(sites):
        site.style_notes = f"private-{i}"
        db.commit()
        path = f"{BASE}/{site.id}"
        assert client.get(path, headers=owner).status_code == 404
        assert client.post(path + "/chat", headers=owner, json={"question":"profile"}).status_code == 404
        if i == 1:
            assert client.post(path + "/activate", headers=owner).status_code == 409
            monkeypatch.setattr(get_settings(), "workspace_multiple_clients", True)
        for _ in range(2):
            assert client.post(path + "/activate", headers=owner).json()["id"] == str(site.id)
        assert len(client.get(BASE, headers=owner).json()["clients"]) == i+1
        assert client.post(path+"/chat", headers=owner, json={"question": f"profile {i}"}).status_code == 200
        assert client.post(path+"/chat", headers=owner, json={"question":"profile", "history":[]}).status_code == 422
    assert client.get(BASE + "/eligible", headers=owner).json() == []
    for i in (0,1,2,0):
        res = client.get(f"{BASE}/{sites[i].id}", headers=owner)
        assert "no-store" in res.headers["cache-control"]
        assert res.json()["history"][0]["question"] == f"profile {i}"
        assert len(res.json()["history"]) == 1
        for other in range(3):
            assert (f"private-{other}" in res.text) == (other == i)
    assert db.query(SyncJob).count() == 0


def test_shared_numbers_and_changed_property(client, db, owner, pilot_site):
    site = pilot_site
    _google(db, site)
    _job(db, site, PREVIOUS_START, AS_OF)
    _traffic(db, site, AS_OF, OrganicChannel.PAID_SEARCH, 5, 2)
    _traffic(db, site, AS_OF, OrganicChannel.ORGANIC_SEARCH, 5, 1)
    db.flush()
    job = db.query(SyncJob).filter_by(client_id=site.id).one()
    job.params_json = {"ga4_extract": {**job.params_json["ga4_extract"], "traffic_dates": [str(AS_OF)]}}
    db.commit()
    path = f"{BASE}/{site.id}"
    client.post(path+"/activate", headers=owner)
    def folder():
        return client.get(path, params={"as_of": str(AS_OF)}, headers=owner).json()
    def ask():
        return client.post(path+"/chat", json={"question":"Leads and rate?", "as_of":str(AS_OF)},
                           headers=owner).json()["answer"]
    assert "not verified" in ask()
    assert folder()["comparison"]["metrics"]["leads"]["value"] == 3
    payload = {"as_of":str(AS_OF),"revision":folder()["revision"],"confirmed":["google","ga4","events"]}
    assert client.post(path+"/check", headers=owner, json=payload).status_code == 200
    assert client.post(path+"/check", headers=owner, json=payload).status_code == 409
    metrics = folder()["report"]["metrics"]
    assert [metrics[k]["value"] for k in ("leads","paid_leads","lead_rate","visits","clicks")] == [3,2,30,10,28]
    answer = ask()
    assert "all channels" in answer and "filters are not applied" in answer
    assert "Leads · 3 " in answer and "Paid leads · 2 " in answer and "Lead rate · 30.0%" in answer
    db.query(Integration).filter_by(client_id=site.id, provider=IntegrationProvider.GA4).update(
        {"external_property_id":"new-property"})
    db.commit()
    assert "Leads · not verified" in ask()
    assert folder()["report"]["metrics"]["clicks"]["value"] == 28


def test_budget_and_no_sends(client, db, owner, client_a, client_b, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "workspace_multiple_clients", True)
    monkeypatch.setattr(settings, "ask_monthly_cap_usd", float(workspace_chat.RESERVE))
    monkeypatch.setattr(settings, "anthropic_api_key", "fake")
    calls = []
    def classify(question):
        calls.append(question)
        return "profile", workspace_chat.RESERVE
    monkeypatch.setattr(workspace_chat,"classify",classify)
    for site in (client_a, client_b):
        path = f"{BASE}/{site.id}"
        client.post(path+"/activate",headers=owner)
        assert "only read" in client.post(path+"/chat",headers=owner,json={"question":"send report"}).json()["answer"]
        for expected in [200,429]:
            assert client.post(path+"/chat",headers=owner,json={"question":"what matters?"}).status_code == expected
    assert len(calls) == 2
    assert Decimal(str(client.get(BASE,headers=owner).json()["total_usd"])) == 2 * workspace_chat.RESERVE
    assert db.query(WorkspaceTurn).count() == 4


@pytest.mark.parametrize("hidden", [False, True])
def test_legacy_lead_edits_cannot_bypass_preview(client, db, owner, client_a, hidden):
    from tests.test_workspace_remeasure import seed_history
    from app.services.workspace_remeasure import current_events

    seed_history(db, client_a)
    path = f"{BASE}/{client_a.id}"
    client.post(path+"/activate", headers=owner)
    if hidden:
        assert client.post(path+"/deactivate", headers=owner).status_code == 200
    res = client.post(f"/clients/{client_a.id}/baseline/lead-conversions", headers=owner,
                      json={"lead_events": ["form"]})
    assert res.status_code == 409
    assert current_events(db, client_a) == []
    assert db.query(SyncJob).count() == 0
    if hidden:
        assert client.post(path+"/activate", headers=owner).status_code == 200
    preview = client.post(path+"/preview", headers=owner, json={"events": ["form"]}).json()
    assert preview["needs_approval"] and preview["start"] and preview["end"]
    assert db.query(SyncJob).count() == 0
    assert client.post(path+"/confirm", headers=owner, json={"events":["other"], "token":preview["token"]}).status_code == 409
    assert db.query(SyncJob).count() == 0


def test_hide_preserves_private_turns_and_slot(client, db, owner, client_a, client_b, monkeypatch):
    a, b = [f"{BASE}/{site.id}" for site in (client_a, client_b)]
    assert client.post(a+"/activate", headers=owner).status_code == 200
    assert client.post(a+"/chat", headers=owner, json={"question":"profile"}).status_code == 200
    assert client.post(a+"/deactivate", headers=owner).status_code == 200
    assert client.get(a, headers=owner).status_code == 404
    assert client.get(BASE, headers=owner).json()["clients"] == []
    assert client.post(b+"/activate", headers=owner).status_code == 409
    monkeypatch.setattr(get_settings(), "workspace_multiple_clients", True)
    assert client.post(b+"/activate", headers=owner).status_code == 200
    assert not client.get(b, headers=owner).json()["history"]
    client.post(b+"/deactivate", headers=owner)
    client.post(a+"/activate", headers=owner)
    assert client.get(a, headers=owner).json()["history"][0]["question"] == "profile"


@pytest.mark.parametrize("text", ["clicks in October", "leads last year", "leads from organic search",
                                  "which pages got the most clicks", "visits to /pricing"])
def test_no_silent_filter_substitution(text):
    assert workspace_chat.view_for(text) == "filter"
    assert workspace_chat.view_for("What is our lead goal?") == "profile"


def test_rate_uses_report_precision():
    from app.services.workspace_metrics import _ga4_period
    from app.services.pilot_lead_measurement import LeadSessionPeriod, LeadSessionMetrics
    period = LeadSessionPeriod(start_date=PREVIOUS_START, end_date=AS_OF, status="measured", visits=234,
        all_channels=LeadSessionMetrics(sessions=234, lead_sessions=10, lead_rate_pct=1000/234))
    assert _ga4_period(period, True)["lead_rate"][0] == 4.27


def test_reject_untrusted_job_approval(client, client_a, owner, db):
    res = client.post("/jobs", headers={**owner, "X-OrganicIQ-Client-Id": str(client_a.id)}, json={
        "source":"ga4", "start_date":"2025-11-01", "end_date":"2025-12-26",
        "params":{"workspace_remeasure":{"events":["form"]}, "lead_remeasure":True}})
    assert res.status_code in (400, 422)
    assert db.query(SyncJob).count() == 0


def test_three_folders_isolate_metrics_and_chat(client, db, owner, client_a, client_b, tier, monkeypatch):
    from app.models.gsc import FactGscDaily
    from tests.test_pilot_lead_measurement import configure_pilot, _both_periods

    monkeypatch.setattr(get_settings(), "workspace_multiple_clients", True)
    group = ClientGroup(name="Related", slug="related")
    db.add(group)
    db.flush()
    client_a.group_id = client_b.group_id = group.id
    paths = []
    period = {"as_of": str(AS_OF)}
    for i, site in enumerate((client_a, client_b, _make_client(db, tier, "Outside"))):
        configure_pilot(db, site)
        _google(db, site)
        _both_periods(db, site)
        _traffic(db, site, AS_OF, OrganicChannel.PAID_SEARCH, (i + 1) * 5, i + 1)
        db.flush()
        db.query(FactGscDaily).filter_by(client_id=site.id, clicks=1).update({"clicks": i + 1})
        db.commit()
        path = f"{BASE}/{site.id}"
        paths.append(path)
        assert client.post(path + "/activate", headers=owner).status_code == 200
        revision = client.get(path, params=period, headers=owner).json()["revision"]
        payload = dict(period, revision=revision, confirmed=["google", "ga4", "events"])
        assert client.post(path + "/check", json=payload, headers=owner).status_code == 200
        reply = client.post(path + "/chat", json=dict(period, question="Google clicks"), headers=owner)
        assert reply.status_code == 200
    for i in (0, 1, 2, 0):
        data = client.get(paths[i], params=period, headers=owner).json()
        expected = 28 * (i + 1)
        assert data["report"]["metrics"]["clicks"]["value"] == expected
        metrics = data["report"]["metrics"]
        visits, leads = 280 + 5 * (i + 1), 28 + i + 1
        assert metrics["visits"]["value"] == visits
        assert metrics["leads"]["value"] == leads
        assert metrics["paid_leads"]["value"] == i + 1
        rate = round(100 * leads / visits, 2)
        assert metrics["lead_rate"]["value"] == rate
        assert f"Lead rate · {rate}%" in data["history"][0]["answer"]
        answer = data["history"][0]["answer"]
        assert f"Visits · {visits} vs" in answer and f"Leads · {leads} vs" in answer
        assert f"Paid leads · {i + 1} vs" in answer
        assert len(data["history"]) == 1
        assert f"clicks · {expected} vs {expected}" in data["history"][0]["answer"].lower()


def test_concurrent_workspace_calls_reserve_once(client, db, owner, admin_user, client_a, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from fastapi import HTTPException
    from sqlalchemy.orm import Session

    from app.api.routers.workspace import Question, chat

    settings = get_settings()
    monkeypatch.setattr(settings, "ask_monthly_cap_usd", float(workspace_chat.RESERVE))
    monkeypatch.setattr(settings, "anthropic_api_key", "fake")
    monkeypatch.setattr(workspace_chat, "classify", lambda q: ("profile", workspace_chat.RESERVE))
    site_id = client_a.id
    assert client.post(f"{BASE}/{site_id}/activate", headers=owner).status_code == 200
    engine, user_id = db.get_bind(), admin_user.id
    start = Barrier(2)

    def ask():
        with Session(engine) as session:
            user = session.get(User, user_id)
            start.wait(timeout=5)
            try:
                chat(site_id, Question(question="What matters?"), session, user)
                return 200
            except HTTPException as exc:
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(ask) for _ in range(2)]
        assert sorted(f.result(timeout=15) for f in futures) == [200, 429]
    assert db.query(WorkspaceTurn).count() == 1
