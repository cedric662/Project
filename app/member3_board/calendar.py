"""MEMBER 3 - Outlook Calendar link.

1. Every confirmed task with a deadline becomes an event in the OWNER's Outlook Calendar, with a
   15-minute reminder. The event follows the task: new deadline -> event moves, task done -> event removed.
2. Meetings already in the user's Outlook Calendar trigger a pop-up here 15 minutes before they start.

Both only work for users who connected Microsoft (Messages -> Microsoft 365). For everyone else
these functions quietly do nothing.
"""
import time
from datetime import datetime, timedelta, timezone

from flask import current_app

from ..shared.db import execute
from ..shared.microsoft import GraphClient, GraphError

# tasks.calendar_event_id holds "<user id>:<event id>" so we know WHOSE calendar the event is in.
_WATCHED = {"due_date", "status", "owner_id", "action"}


def _event_payload(task):
    hour = current_app.config["CALENDAR_EVENT_HOUR"]
    start = datetime.strptime(task.due_date, "%Y-%m-%d").replace(hour=hour)
    zone = current_app.config["MS_TIMEZONE"]
    return {
        "subject": f"Task due: {task.action[:120]}",
        "body": {"contentType": "text",
                 "content": f"From CLA Task Hub.\nEngagement: {task.engagement_code or 'none'}\nTask #{task.task_id}"},
        "start": {"dateTime": start.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": zone},
        "end": {"dateTime": (start + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": zone},
        "isReminderOn": True,
        "reminderMinutesBeforeStart": current_app.config["MEETING_ALERT_MINUTES"],
        "showAs": "free",
    }


def sync_task_event(task, changed=None, raise_errors=False):
    """Create, move or remove the Outlook event for this task. Registered as a Task.after_update hook,
    so it runs whenever a task changes. `changed` is the set of fields that changed (None = force)."""
    if changed is not None and not (changed & _WATCHED):
        return
    try:
        wants_event = bool(task.is_open and task.due_date and task.owner_id)
        old_user, old_event = None, None
        if task.calendar_event_id and ":" in task.calendar_event_id:
            old_user, old_event = task.calendar_event_id.split(":", 1)
            old_user = int(old_user)

        # Remove the old event if it is no longer wanted, or it sits in a previous owner's calendar.
        if old_event and (not wants_event or old_user != task.owner_id):
            client = GraphClient.for_user(old_user)
            if client:
                try:
                    client.delete(f"/me/events/{old_event}")
                except GraphError:
                    pass                                  # already deleted by the user: fine
            _save(task, None)
            old_event = None

        if not wants_event:
            return
        client = GraphClient.for_user(task.owner_id)
        if client is None:
            if raise_errors:
                raise GraphError("The task owner has not connected their Microsoft account.")
            return
        if old_event:
            client.patch(f"/me/events/{old_event}", _event_payload(task))
        else:
            event = client.post("/me/events", _event_payload(task))
            _save(task, f"{task.owner_id}:{event['id']}")
    except GraphError:
        if raise_errors:
            raise
        # Best effort: a calendar problem must never stop someone updating a task.


def _save(task, value):
    execute("UPDATE tasks SET calendar_event_id = ? WHERE task_id = ?", (value, task.task_id))
    task.calendar_event_id = value


# ---------------- meeting pop-ups ----------------
_meeting_cache = {}        # user_id -> (time fetched, [events])  so we ask Microsoft at most every 5 minutes


def upcoming_meetings(user_id):
    """Meetings in this user's Outlook Calendar that start within the next 15 minutes."""
    client = GraphClient.for_user(user_id)
    if client is None:
        return []
    fetched_at, events = _meeting_cache.get(user_id, (0, []))
    if time.time() - fetched_at > 300:
        now = datetime.now(timezone.utc)
        url = ("/me/calendarView?startDateTime={}&endDateTime={}&$select=id,subject,start&$orderby=start/dateTime&$top=10"
               .format(now.strftime("%Y-%m-%dT%H:%M:%S"), (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")))
        try:
            events = client.get(url).get("value", [])
        except GraphError:
            events = []
        _meeting_cache[user_id] = (time.time(), events)

    soon = []
    limit = current_app.config["MEETING_ALERT_MINUTES"]
    for event in events:
        if (event.get("subject") or "").startswith("Task due:"):
            continue                                       # our own deadline events already have a reminder
        try:                                               # Graph returns UTC like 2026-11-12T01:30:00.0000000
            start = datetime.strptime(event["start"]["dateTime"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        minutes = (start - datetime.now(timezone.utc)).total_seconds() / 60
        if 0 <= minutes <= limit:
            soon.append({"id": event["id"], "subject": event.get("subject") or "Meeting", "minutes": round(minutes)})
    return soon
