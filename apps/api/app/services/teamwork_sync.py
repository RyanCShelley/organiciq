"""A subtask finished in Teamwork marks its part done here.

Sending an action to Teamwork makes one subtask per part (`part-1`, `part-2`, ...). The people doing the work tick those off in Teamwork, so
this asks Teamwork, when the plan is checked and once a day, which of an action's subtasks are completed and marks those parts done, with who
completed them and when.

A tick in Teamwork says someone finished the work, not that the page shows it. So after marking, the live page is checked for the same parts:
when it shows the change the part says so, and when it does not the part reads "Done in Teamwork, not seen live yet". Nothing is ever written to
Teamwork, and un-completing a subtask there does not undo the part here (a part is undone on the plan).

A task deleted in Teamwork is noticed here too. While any part is still open the parent task is asked for first: when Teamwork no longer has it
the task is marked removed, and the plan offers to send it again. A single subtask deleted under a task that is still there is forgotten, so
sending again makes only that one.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.integrations import teamwork
from app.models.client import Client
from app.models.engine_task import EngineTask
from app.services import part_done

logger = logging.getLogger("organiciq.teamwork_sync")


def _subtask_ids(task: EngineTask, index: int, parts: list[dict[str, Any]]) -> list[str]:
    """The Teamwork subtasks that, when completed, finish this part. A growth action's parts are its subtasks; any other action is one part
    that all of its steps' subtasks make up."""
    made = dict(task.teamwork_subtasks or {})
    if task.kind == "growth_action":
        found = made.get(f"part-{index + 1}")
        return [found] if found else []
    return list(made.values()) if len(parts) == 1 else []


def sync_task(db: Session, client: Client, task: EngineTask, *, force: bool = False) -> dict[str, Any]:
    """Mark parts done for subtasks completed in Teamwork, and notice a task or subtask deleted there.

    Returns {"checked": n, "marked": n, "error": str | None, "removed": bool, "subtasks_removed": n}."""
    out: dict[str, Any] = {"checked": 0, "marked": 0, "error": None, "removed": False, "subtasks_removed": 0}
    if not teamwork.configured() or task.teamwork_removed_at or not (task.teamwork_task_id or task.teamwork_subtasks):
        return out
    parts = part_done.parts_of(task)
    if task.teamwork_task_id and any(p.get("status") != "done" for p in parts):
        try:
            teamwork.task_status(task.teamwork_task_id)
        except teamwork.TeamworkGone:
            task.teamwork_removed_at = datetime.now(timezone.utc)
            db.commit()
            out["removed"] = True
            return out
        except teamwork.TeamworkError as exc:
            out["error"] = str(exc)
            return out
    cache: dict[str, teamwork.TaskStatus | None] = {}  # None: Teamwork no longer has that subtask

    def status_of(subtask_id: str) -> teamwork.TaskStatus | None:
        if subtask_id not in cache:
            try:
                cache[subtask_id] = teamwork.task_status(subtask_id)
            except teamwork.TeamworkGone:
                cache[subtask_id] = None
        return cache[subtask_id]

    for i, part in enumerate(parts):
        if part.get("status") == "done" or (part.get("no_auto") and not force):
            continue
        ids = _subtask_ids(task, i, parts)
        if not ids:
            continue
        out["checked"] += 1
        try:
            statuses = [status_of(s) for s in ids]
        except teamwork.TeamworkError as exc:
            out["error"] = str(exc)
            break
        # A Site Health finding still needs a fresh crawl and manual review.
        # Keep detecting deleted subtasks above, even if every known step is ticked.
        if task.rule_id.startswith("SH-"):
            continue
        if not all(s is not None and s.done for s in statuses):
            continue
        last = max(statuses, key=lambda s: s.completed_at or "")
        who = last.completed_by or "Teamwork"
        when = (last.completed_at or datetime.now(timezone.utc).isoformat())[:10]
        part_done.set_part(db, client, task, i, True, f"{who} in Teamwork", how=f"The Teamwork subtask was completed by {who} on {when}.")
        out["marked"] += 1
    gone = {subtask_id for subtask_id, found in cache.items() if found is None}
    if gone:
        task.teamwork_subtasks = {key: value for key, value in (task.teamwork_subtasks or {}).items() if value not in gone}
        db.commit()
        out["subtasks_removed"] = len(gone)
    return out
