"""Snapshot one client's headline numbers by month, and compare two snapshots.

Made for re-pulling a client's history (for example GA4, after organic became GA4's Organic Search channel): take a
snapshot, re-pull, take another, and compare them, so every number that moved is listed with how far.

Read-only. It reads the stored facts with the app's current definitions (lead_conversions.counted_events with lead
exclusions, rank_engine's primary engine, llm_report's AI visibility and share of voice). It calls no provider and
writes nothing to the database.

Usage, on the API service:

    # Before the re-pull: numbers, plus the raw GA4 rows the re-pull will replace
    python -m app.metric_snapshot --client sma-marketing --months 2026-06:2026-11 --out /tmp/sma-before.json --raw /tmp/sma-before-raw

    # After the re-pull has finished
    python -m app.metric_snapshot --client sma-marketing --months 2026-06:2026-11 --out /tmp/sma-after.json

    # What moved
    python -m app.metric_snapshot --compare /tmp/sma-before.json /tmp/sma-after.json
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.bing_stats import FactBingQueryStat
from app.models.client import Client
from app.models.ga4 import FactGa4Event, FactGa4Traffic
from app.models.gsc import FactGscDaily
from app.models.llm_visibility import ClientLlmSettings, LlmResponse, LlmRun
from app.models.seranking import FactSerRanking

MONTH_FORMAT = "%Y-%m"


def _months(spec: str) -> list[str]:
    """`2026-06:2026-11` or `2026-09,2026-10` -> ["2026-06", ...]."""
    if ":" in spec:
        first, last = (datetime.strptime(x.strip(), MONTH_FORMAT).date() for x in spec.split(":", 1))
        out, cur = [], first
        while cur <= last:
            out.append(cur.strftime(MONTH_FORMAT))
            cur = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        return out
    return [datetime.strptime(x.strip(), MONTH_FORMAT).strftime(MONTH_FORMAT) for x in spec.split(",") if x.strip()]


def _bounds(month: str) -> tuple[date, date]:
    first = datetime.strptime(month, MONTH_FORMAT).date()
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, date.fromordinal(nxt.toordinal() - 1)


def _num(value: Any) -> float | None:
    return None if value is None else round(float(value), 2)


def _ga4(db: Session, client: Client, first: date, last: date) -> dict[str, Any]:
    from app.services import lead_rate
    from app.services.lead_conversions import counted_events
    from app.services.lead_exclusions import not_excluded

    in_month = (FactGa4Traffic.client_id == client.id, FactGa4Traffic.date >= first, FactGa4Traffic.date <= last)
    rows = db.query(FactGa4Traffic.channel, func.sum(FactGa4Traffic.sessions), func.sum(FactGa4Traffic.engaged_sessions)).filter(*in_month).group_by(FactGa4Traffic.channel).all()
    by_channel = {(c.value if hasattr(c, "value") else str(c)): _num(s) for c, s, _ in rows}
    events = counted_events(db, client)
    leads_by_channel: dict[str, float | None] = {}
    if events:
        for c, n in (
            db.query(FactGa4Event.channel, func.sum(FactGa4Event.event_count))
            .filter(FactGa4Event.client_id == client.id, FactGa4Event.date >= first, FactGa4Event.date <= last,
                    FactGa4Event.event_name.in_(events), not_excluded(db, client.id))
            .group_by(FactGa4Event.channel)
        ):
            leads_by_channel[c.value if hasattr(c, "value") else str(c)] = _num(n)
    days = db.query(func.count(func.distinct(FactGa4Traffic.date))).filter(*in_month).scalar() or 0
    return {
        "days_with_data": int(days),
        "sessions": _num(sum(s or 0 for s in by_channel.values())) if rows else None,
        "engaged_sessions": _num(sum(e or 0 for _, _, e in rows)) if rows else None,
        "sessions_by_channel": by_channel,
        "lead_events": events,
        "leads": _num(sum(v or 0 for v in leads_by_channel.values())) if events else None,
        "leads_by_channel": leads_by_channel,
        # Visits with a lead ÷ visits (services/lead_rate): None until GA4 history is re-pulled with it.
        "lead_rate_pct": _num(lead_rate.measure(db, client.id, first, last).rate_pct) if events else None,
        "lead_rate_by_channel": {
            (c.value if hasattr(c, "value") else str(c)): _num(r.rate_pct)
            for c, r in lead_rate.grouped(db, client.id, first, last, FactGa4Traffic.channel).items()
        } if events else {},
    }


def _gsc(db: Session, client: Client, first: date, last: date) -> dict[str, Any]:
    imp, clk, wpos, days = db.query(
        func.sum(FactGscDaily.impressions), func.sum(FactGscDaily.clicks),
        func.sum(FactGscDaily.average_position * FactGscDaily.impressions), func.count(func.distinct(FactGscDaily.date)),
    ).filter(FactGscDaily.client_id == client.id, FactGscDaily.date >= first, FactGscDaily.date <= last).one()
    properties = [p for (p,) in db.query(func.distinct(FactGscDaily.gsc_site_url)).filter(
        FactGscDaily.client_id == client.id, FactGscDaily.date >= first, FactGscDaily.date <= last)]
    return {"days_with_data": int(days or 0), "impressions": _num(imp), "clicks": _num(clk),
            "position": _num(float(wpos) / float(imp)) if imp else None, "properties": sorted(properties)}


def _bing(db: Session, client: Client, first: date, last: date) -> dict[str, Any]:
    imp, clk, weeks = db.query(func.sum(FactBingQueryStat.impressions), func.sum(FactBingQueryStat.clicks), func.count(func.distinct(FactBingQueryStat.week_start))).filter(
        FactBingQueryStat.client_id == client.id, FactBingQueryStat.week_start >= first, FactBingQueryStat.week_start <= last).one()
    return {"weeks": int(weeks or 0), "impressions": _num(imp), "clicks": _num(clk)}


def _ranks(db: Session, client: Client, first: date, last: date) -> dict[str, Any]:
    from app.services.rank_engine import describe, on_primary

    keep = on_primary(db, client.id, FactSerRanking.site_engine_id)
    day = db.query(func.max(FactSerRanking.date)).filter(FactSerRanking.client_id == client.id, keep, FactSerRanking.date >= first, FactSerRanking.date <= last).scalar()
    if day is None:
        return {"checked_on": None}
    positions = [float(p or 0) for (p,) in db.query(FactSerRanking.position).filter(FactSerRanking.client_id == client.id, keep, FactSerRanking.date == day)]
    ranked = [p for p in positions if 0 < p <= 100]
    return {"checked_on": day.isoformat(), "engine": describe(db, client.id), "tracked": len(positions), "top100": len(ranked),
            "top10": sum(1 for p in ranked if p <= 10), "average_position": _num(sum(ranked) / len(ranked)) if ranked else None}


def _ai(db: Session, client: Client, first: date, last: date) -> dict[str, Any]:
    from app.llm_visibility import report

    run = (db.query(LlmRun).filter(LlmRun.client_id == client.id, LlmRun.status == "completed",
                                   LlmRun.started_at >= datetime.combine(first, datetime.min.time(), tzinfo=timezone.utc),
                                   LlmRun.started_at <= datetime.combine(last, datetime.max.time(), tzinfo=timezone.utc))
           .order_by(LlmRun.started_at.desc()).first())
    if run is None:
        return {"run_date": None}
    rows = report.headline(db.query(LlmResponse).filter(LlmResponse.run_id == run.id).all())
    summary = report.summary(rows, None)
    brand = (db.query(ClientLlmSettings.brand_name).filter(ClientLlmSettings.client_id == client.id).scalar() or client.client_name or "").strip()
    me = next((s for s in report.pooled_share_of_voice(rows, brand) if s["is_self"]), None)
    return {"run_date": run.started_at.date().isoformat(), "answers": summary["responses"],
            "visibility_rate": summary["visibility_rate"]["current"], "share_of_voice_pct": me["share_pct"] if me else None}


def snapshot(db: Session, client: Client, months: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"client": client.slug, "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "path_prefix": client.path_prefix, "months": {}}
    for month in months:
        first, last = _bounds(month)
        out["months"][month] = {"ga4": _ga4(db, client, first, last), "gsc": _gsc(db, client, first, last),
                                "bing": _bing(db, client, first, last), "ranks": _ranks(db, client, first, last),
                                "ai": _ai(db, client, first, last)}
    return out


def export_raw(db: Session, client: Client, months: list[str], folder: Path) -> list[Path]:
    """The stored GA4 rows for the months, as CSV: what a GA4 re-pull replaces, kept so it can be checked row by row."""
    first, last = _bounds(months[0])[0], _bounds(months[-1])[1]
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for model, columns in (
        (FactGa4Traffic, ("date", "normalized_url", "session_source", "session_medium", "channel", "sessions", "engaged_sessions", "views", "lead_sessions")),
        (FactGa4Event, ("date", "normalized_url", "session_source", "session_medium", "channel", "event_name", "event_count")),
    ):
        path = folder / f"{model.__tablename__}.csv"
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(columns)
            for row in db.query(*(getattr(model, c) for c in columns)).filter(model.client_id == client.id, model.date >= first, model.date <= last).order_by(model.date).yield_per(5000):
                writer.writerow([v.value if hasattr(v, "value") else v for v in row])
        written.append(path)
    return written


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    return {prefix: value}


def compare(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Every value that differs between two snapshots, by month and metric, with the change."""
    a, b = _flatten(before.get("months", {})), _flatten(after.get("months", {}))
    rows = []
    for key in sorted(set(a) | set(b)):
        old, new = a.get(key), b.get(key)
        if old == new:
            continue
        change = None
        if isinstance(old, (int, float)) and isinstance(new, (int, float)) and not isinstance(old, bool):
            change = {"delta": round(new - old, 2), "pct": round((new - old) / old * 100, 1) if old else None}
        month, _, metric = key.partition(".")
        rows.append({"month": month, "metric": metric, "before": old, "after": new, **(change or {})})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--client", help="client slug")
    parser.add_argument("--months", help="2026-06:2026-11 or 2026-09,2026-10")
    parser.add_argument("--out", help="write the snapshot here (JSON); printed when omitted")
    parser.add_argument("--raw", help="also write the client's stored GA4 rows for the months to this folder (CSV)")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="list what moved between two snapshots")
    args = parser.parse_args(argv)

    if args.compare:
        before, after = (json.loads(Path(p).read_text()) for p in args.compare)
        changes = compare(before, after)
        for r in changes:
            pct = f" ({r['pct']:+.1f}%)" if r.get("pct") is not None else ""
            print(f"{r['month']}  {r['metric']}: {r['before']} -> {r['after']}{pct}")
        print(f"{len(changes)} values changed.")
        return 0
    if not args.client or not args.months:
        parser.error("--client and --months are required unless --compare is given")

    from app.core.db import SessionLocal

    with SessionLocal() as db:
        client = db.query(Client).filter(Client.slug == args.client).one_or_none()
        if client is None:
            print(f"No client with slug {args.client!r}", file=sys.stderr)
            return 1
        months = _months(args.months)
        data = snapshot(db, client, months)
        if args.raw:
            for path in export_raw(db, client, months, Path(args.raw)):
                print(f"wrote {path}", file=sys.stderr)
        db.rollback()  # read-only: nothing to keep
    text = json.dumps(data, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text)
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
