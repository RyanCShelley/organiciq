from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.config import OrganicChannel
from app.models.ga4 import FactGa4Traffic
from app.models.integration import ConnectionStatus, Integration, IntegrationProvider
from app.models.job import SyncJob, SyncJobStatus, ValidationStatus
from app.services import jobs, lead_remeasure, workspace_remeasure


def seed_history(db, client):
    _, end = lead_remeasure.backfill_window("ga4", 25)
    start = end - timedelta(days=60)
    db.add(FactGa4Traffic(client_id=client.id, date=start, normalized_url="/", raw_url="/", channel=OrganicChannel.OTHER, sessions=5))
    ga4 = db.query(Integration).filter_by(client_id=client.id, provider=IntegrationProvider.GA4).one()
    ga4.external_property_id = "12345"
    ga4.connection_status = ConnectionStatus.CONNECTED
    db.commit()
    return start, end


def test_preview_and_confirm_exact_history(db, client_a):
    start, end = seed_history(db, client_a)
    wanted = ["lead_form", "phone_call"]
    proposal = workspace_remeasure.preview(db, client_a, wanted)
    assert proposal["start"] == start.isoformat()
    assert proposal["end"] == end.isoformat()
    assert proposal["needs_approval"]
    assert proposal["reason"] is None
    assert not db.query(SyncJob).count()
    assert workspace_remeasure.current_events(db, client_a) == []

    confirmed = workspace_remeasure.confirm(db, client_a, wanted, proposal["token"])
    job = db.query(SyncJob).filter_by(client_id=client_a.id).one()
    assert confirmed["job_id"] == str(job.id)
    assert (job.start_date, job.end_date) == (start, end)
    assert workspace_remeasure.current_events(db, client_a) == wanted
    assert workspace_remeasure.approved_scope_matches(db, job)
    assert lead_remeasure.in_progress(db, client_a)
    assert workspace_remeasure.history_unverified(db, client_a)
    with pytest.raises(HTTPException) as error:
        workspace_remeasure.confirm(db, client_a, wanted, proposal["token"])
    assert error.value.status_code == 409
    job.status = SyncJobStatus.PARTIAL
    job.validation_status = ValidationStatus.PASSED
    job.fact_watermark = end - timedelta(days=1)
    db.commit()
    assert workspace_remeasure.history_unverified(db, client_a)
    job.status = SyncJobStatus.SUCCESSFUL
    job.fact_watermark = end
    db.commit()
    assert not workspace_remeasure.history_unverified(db, client_a)


@pytest.mark.parametrize("changed", ["events", "client", "property", "span", "queued-job"])
def test_changed_approval_is_rejected_without_writes(db, client_a, client_b, changed):
    start, end = seed_history(db, client_a)
    reviewed = workspace_remeasure.preview(db, client_a, ["lead"])
    target = client_b if changed == "client" else client_a
    if changed == "property":
        ga4 = db.query(Integration).filter_by(client_id=client_a.id, provider=IntegrationProvider.GA4).one()
        ga4.external_property_id = "99999"
    elif changed == "span":
        db.add(FactGa4Traffic(client_id=client_a.id, date=start - timedelta(days=1), normalized_url="/",
                             raw_url="/", channel=OrganicChannel.OTHER, sessions=5))
    elif changed == "queued-job":
        db.add(SyncJob(client_id=client_a.id, source="ga4", status=SyncJobStatus.QUEUED,
                       start_date=start, end_date=end))
    db.commit()
    with pytest.raises(HTTPException) as error:
        workspace_remeasure.confirm(db, target, ["other" if changed == "events" else "lead"], reviewed["token"])
    assert error.value.status_code == 409
    assert workspace_remeasure.current_events(db, target) == []
    assert db.query(SyncJob).count() == (1 if changed == "queued-job" else 0)


def test_remeasure_without_history_saves_settings_without_job(db, client_a):
    reviewed = workspace_remeasure.preview(db, client_a, ["form"])
    assert not reviewed["needs_approval"]
    assert reviewed["start"] is None and reviewed["end"] is None
    confirmed = workspace_remeasure.confirm(db, client_a, ["form"], reviewed["token"])
    assert confirmed["changed"] and confirmed["job_id"] is None
    assert workspace_remeasure.current_events(db, client_a) == ["form"]
    assert not db.query(SyncJob).count()


def test_only_one_historical_pull_is_claimed_across_clients(db, engine, client_a, client_b):
    start, end = seed_history(db, client_a)
    reviewed = workspace_remeasure.preview(db, client_a, ["form"])
    workspace_remeasure.confirm(db, client_a, ["form"], reviewed["token"])
    db.add(SyncJob(client_id=client_b.id, source="ga4", status=SyncJobStatus.QUEUED,
                   start_date=start, end_date=end, params_json={"lead_remeasure": True}))
    db.commit()

    first = jobs.claim_next_job(db, "ga4")
    assert first and first.status == SyncJobStatus.FETCHING
    with Session(engine) as other:
        assert jobs.claim_next_job(other, "ga4") is None
        jobs.mark_job_failed(db, first, "test failure")
        assert not lead_remeasure.due(db, client_a)
        assert jobs.claim_next_job(other, "ga4").client_id == client_b.id
    reviewed = workspace_remeasure.preview(db, client_a, ["form"])
    assert reviewed["needs_approval"]


def test_worker_holds_job_when_scope_changed(db, client_a, monkeypatch):
    seed_history(db, client_a)
    reviewed = workspace_remeasure.preview(db, client_a, ["lead"])
    workspace_remeasure.confirm(db, client_a, ["lead"], reviewed["token"])
    job = jobs.claim_next_job(db, "ga4")
    client_a.path_prefix = "/new-folder"
    db.commit()

    def unexpected_handler():
        pytest.fail("GA4 should never run after the approved scope changed")

    monkeypatch.setattr(jobs, "_job_handlers", unexpected_handler)
    assert jobs.process_job(db, job).status == SyncJobStatus.FAILED


def test_fetch_uses_only_approved_scope(db, client_a, monkeypatch):
    from app.ingestion.ga4 import fetch

    seed_history(db, client_a)
    reviewed = workspace_remeasure.preview(db, client_a, ["lead"])
    workspace_remeasure.confirm(db, client_a, ["lead"], reviewed["token"])
    job = jobs.claim_next_job(db, "ga4")

    def unexpected_call(*args, **kwargs):
        pytest.fail("GA4 should never obtain a token or send a request after the approved scope changed")

    monkeypatch.setattr(fetch, "client_has_google_credentials", lambda *args: True)
    monkeypatch.setattr(fetch, "access_token_for_client", unexpected_call)
    client_a.path_prefix = "/new-folder"
    db.commit()
    with pytest.raises(ValueError, match="approved GA4"):
        fetch.fetch_ga4(db, job)


def test_claim_respects_running_lease_even_if_the_old_job_was_cleared(db, engine, client_a):
    seed_history(db, client_a)
    reviewed = workspace_remeasure.preview(db, client_a, ["form"])
    workspace_remeasure.confirm(db, client_a, ["form"], reviewed["token"])
    with engine.begin() as lease:
        lease.execute(func.pg_advisory_xact_lock(jobs.LEAD_REMEASURE_EXECUTION_LOCK))
        assert jobs.claim_next_job(db, "ga4") is None
    assert jobs.claim_next_job(db, "ga4").client_id == client_a.id
