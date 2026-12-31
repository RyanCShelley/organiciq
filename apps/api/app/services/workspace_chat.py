"""Answer with stored values. A model can select a view, never supply its numbers or run actions."""
from datetime import datetime, timezone
from decimal import Decimal
import re

import httpx
from fastapi import HTTPException
from sqlalchemy import func

from app.ask.engine import DEPTHS, cost_usd
from app.core.settings import get_settings
from app.models.workspace import WorkspaceTurn
from app.models.ask_data import AskDataLog

LABELS = {
    "clicks": "Google clicks", "impressions": "Google impressions",
    "visits": "Visits", "leads": "Leads", "lead_rate": "Lead rate", "paid_leads": "Paid leads",
}
VIEWS = ("report", "profile", "crawl", "checks", "unsupported")
# The only model request is a short classifier. Bound the UTF-8 input at 6k bytes
# plus prompt overhead and the response at 12 tokens. No tools, retries or fallback.
RESERVE = cost_usd("quick", 8192, 12)


def spend(db, owner_id, client_id=None):
    start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    q = db.query(func.sum(WorkspaceTurn.cost_usd)).filter(
        WorkspaceTurn.owner_id == owner_id, WorkspaceTurn.created_at >= start)
    prior = db.query(func.sum(AskDataLog.cost_usd)).filter(AskDataLog.created_at >= start)
    if client_id is not None:
        q = q.filter(WorkspaceTurn.client_id == client_id)
        prior = prior.filter(AskDataLog.client_id == client_id)
    return (q.scalar() or Decimal(0)) + (prior.scalar() or Decimal(0))


def classify(question):
    response = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": get_settings().anthropic_api_key.strip(), "anthropic-version": "2023-06-01"},
        json={"model": DEPTHS["quick"][0], "max_tokens": 12,
              "system": "Select one client view. Return only report (performance), profile (business), "
                        "crawl (site scan), checks (verification), or unsupported (actions and other topics).",
              "messages": [{"role": "user", "content": question}]}, timeout=15,
    )
    response.raise_for_status()
    data = response.json()
    usage = data["usage"]
    name = data["content"][0]["text"].strip().lower()
    return name if name in VIEWS else "unsupported", cost_usd("quick", usage["input_tokens"], usage["output_tokens"])


def view_for(question):
    q = question.casefold()
    if re.search(r"\b(send|publish|email|delete|merge|sync|schedule|approve|create|update|edit)\b", q):
        return "unsupported"
    if re.search(r"\b(profile|goal|customer|audience|voice|competitors?)\b", q):
        return "profile"
    if re.search(r"(?<!\w)/|\b(?:q[1-4]|days?|direct|city|brand|bing|mobile|facebook|chatgpt|ads)\b|\d{4}|\b(organic|referrals?|pages?|url|sources?|channels?|keywords?|cities|"
                 r"country|devices?|campaigns?|yesterday|today|week|month|quarter|year|daily|weekly|monthly|"
                 r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may(?=\s+\d)|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
                 r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b", q):
        return "filter"
    if re.search(r"\b(clicks?|impressions?|traffic|visits?|sessions?|paid|leads?|conversions?|rate|report|numbers|performance|results|compare|summary)\b", q):
        return "report"
    if "crawl" in q:
        return "crawl"
    if re.search(r"\b(checks?|missing|verified|verify|tracking|setup)\b", q):
        return "checks"
    return None


def render(view, folder):
    checks = folder["checks"]
    if view == "filter":
        return "I can compare only the two 28-day periods shown. Set Report through for another end date. Page and channel breakdowns are unavailable except for the paid lead subtotal."
    if view == "unsupported":
        return "I can only read this folder. Ask about its report, profile, crawl or verification checks."
    if view == "profile":
        profile = checks["profile"]
        heading = "Profile" if "profile" in folder["confirmed"] else "Profile · not verified"
        return heading + "\n" + "\n".join(
            f"{key.title()} · {( ', '.join(value) if isinstance(value, list) else value) or 'not verified'}"
            for key, value in profile.items())
    if view == "crawl":
        return "Completed crawl · " + (checks["crawl"] if "crawl" in folder["confirmed"] else "not verified")
    if view == "checks":
        missing = [key for key in checks if key not in folder["confirmed"]]
        return "Not verified · " + ", ".join(missing) if missing else "All five checks confirmed."
    report = folder["report"]
    lines = ["Folder totals · Google Search Console and GA4 (all channels, including paid). Other filters are not applied.",
             f"{report['start']} – {report['end']} vs {report['previous_start']} – {report['previous_end']}"]
    for key, name in LABELS.items():
        metric = report["metrics"][key]
        def display(value):
            if value is None:
                return "not verified"
            return f"{value:,}" + ("%" if key == "lead_rate" else "")
        reason = f" · {metric['reason']}" if metric.get("reason") else ""
        lines.append(f"{name} · {display(metric['value'])} vs {display(metric['previous'])} · {metric['source']}{reason}")
    return "\n".join(lines)


def respond(db, workspace, folder, question):
    # The caller holds the workspace row lock, serializing reservations for this owner/client.
    turn = WorkspaceTurn(client_id=workspace.client_id, owner_id=workspace.owner_id, question=question)
    mode = view_for(question)
    if not mode and get_settings().anthropic_api_key.strip():
        used = spend(db, workspace.owner_id, workspace.client_id)
        if used + RESERVE > Decimal(str(get_settings().ask_monthly_cap_usd)):
            raise HTTPException(429, "Client chat budget reached. The stored report is still available.")
        turn.cost_usd = RESERVE
        db.add(turn)
        db.commit()  # Keep reservation if usage is unknown after a timeout.
        try:
            mode, turn.cost_usd = classify(question)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, AttributeError):
            raise HTTPException(503, "Chat unavailable. The call reservation is held pending reconciliation.") from None
    turn.answer = render(mode or "unsupported", folder)
    db.add(turn)
    db.commit()
    return {"answer": turn.answer}
