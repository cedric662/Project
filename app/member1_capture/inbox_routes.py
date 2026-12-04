"""MEMBER 1 - Inbox: one Outlook-style page with every synced message and the calendar.

Mail view  (3 panes, like Outlook): folders | message list | reading pane, plus a "My day" agenda.
Calendar   (week grid, like Outlook Calendar): meetings from the Outlook Calendar sync and rooms made by hand.

It only shows what Sync now has imported (redacted text). The real mailbox stays in Outlook,
so client details never sit unmasked in the Task Hub database.
"""
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, g, render_template, request

from ..member3_board.meetings import Meeting
from ..shared.db import query
from ..shared.security import login_required
from ..shared.task_model import Task
from .capture_routes import _visible_sources

bp = Blueprint("inbox", __name__, url_prefix="/inbox", template_folder="templates")

# folder key -> (label, extra SQL condition)
FOLDERS = {
    "all": ("All messages", "1 = 1"),
    "outlook": ("Outlook email", "s.channel = 'outlook'"),
    "teams": ("Teams", "s.channel = 'teams'"),
    "notes": ("Notes and PDFs", "s.channel IN ('note','pdf')"),
    "tasks": ("Has tasks", "EXISTS (SELECT 1 FROM tasks t WHERE t.source_id = s.source_id)"),
    "fyi": ("FYI (no task)", "s.status = 'fyi' AND s.held = 0"),
    "held": ("Not sent to AI", "s.held = 1"),
    "blocked": ("Blocked", "s.status IN ('blocked','failed')"),
}
# Inbox-only emails whose real text was deleted (7-day retention) are just stubs: hide them.
LIVE = "NOT (s.held = 1 AND s.original_body IS NULL)"
DAY_START, DAY_END = 8, 20          # hours shown on the calendar grid


def can_see_original(item, user):
    """The real text is personal: only the sender and the recipients (or whoever pasted a note) may read it.
    Everyone else who can see the message through a project gets the redacted text."""
    if not item.get("original_body"):
        return False
    if item.get("mailbox_owner") == user.user_id:
        return True
    people = f"{item.get('sender') or ''} {item.get('recipients') or ''}".lower()
    if user.email and user.email.lower() in people:
        return True
    return item.get("channel") in ("note", "pdf") and item.get("imported_by") == user.user_id


def _readable(row):
    """Row -> dict with 'body' and 'preview'. The owner gets the real text, others the redacted text.
    (The imported text often repeats 'Subject: ...' on its first line, so that line is dropped.)"""
    if row is None:
        return None
    item = dict(row)
    item["is_original"] = can_see_original(item, g.user)
    lines = (item["original_body"] if item["is_original"] else item["redacted_body"] or "").strip().splitlines()
    if lines and lines[0].lower().startswith("subject:"):
        lines = lines[1:]
    item["body"] = "\n".join(lines).strip()
    item["preview"] = " ".join(item["body"].split())[:120]
    item["from_name"] = (item["sender"] or "").split("<")[0].strip().strip('"') or item["sender"]
    return item


def _messages(folder, search):
    where, args = _visible_sources()
    sql = f"""SELECT s.*, e.code AS engagement_code,
                 (SELECT COUNT(*) FROM tasks t WHERE t.source_id = s.source_id) AS task_count
              FROM message_sources s LEFT JOIN engagements e ON e.engagement_id = s.engagement_id
              WHERE {where} AND {FOLDERS[folder][1]} AND {LIVE}"""
    if search:
        sql += " AND (s.subject LIKE ? OR s.sender LIKE ? OR s.redacted_body LIKE ?)"
        args += [f"%{search}%"] * 3
    rows = query(sql + " ORDER BY COALESCE(s.sent_at, s.imported_at) DESC, s.source_id DESC LIMIT 200", args)
    return [_readable(r) for r in rows]


def _folder_counts():
    where, args = _visible_sources()
    return {key: query(f"SELECT COUNT(*) AS n FROM message_sources s WHERE {where} AND {cond} AND {LIVE}", args, one=True)["n"]
            for key, (_, cond) in FOLDERS.items()}


def _week_start(text):
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        day = date.today()
    return day - timedelta(days=day.weekday())


def _place(meeting):
    """Top offset and height (in % of the day column) for the week grid."""
    start = datetime.strptime(meeting.start_at, "%Y-%m-%d %H:%M:%S")
    end = datetime.strptime(meeting.end_at, "%Y-%m-%d %H:%M:%S") if meeting.end_at else start + timedelta(minutes=30)
    span = (DAY_END - DAY_START) * 60
    top = (start.hour - DAY_START) * 60 + start.minute
    bottom = (end.hour - DAY_START) * 60 + end.minute if end.date() == start.date() else span
    top, bottom = max(0, min(top, span - 15)), max(15, min(bottom, span))
    return {"top": top / span * 100, "height": max(bottom - top, 20) / span * 100, "start": start, "end": end}


@bp.route("/")
@login_required
def index():
    view = request.args.get("view", "mail")
    week = _week_start(request.args.get("week"))
    today = date.today()

    # "My day": today's meetings, always shown in the mail view
    agenda = Meeting.list_for(g.user, f"{today} 00:00:00", f"{today + timedelta(days=1)} 00:00:00")
    upcoming = Meeting.list_for(g.user, f"{today + timedelta(days=1)} 00:00:00", f"{today + timedelta(days=8)} 00:00:00")[:5]

    if view == "calendar":
        meetings = Meeting.list_for(g.user, f"{week} 00:00:00", f"{week + timedelta(days=7)} 00:00:00")
        days = [{"date": week + timedelta(days=i), "events": []} for i in range(7)]
        for m in meetings:
            placed = _place(m)
            days[(placed["start"].date() - week).days]["events"].append({"m": m, **placed})
        return render_template("inbox/calendar.html", view="calendar", days=days, week=week, today=today,
                               prev_week=week - timedelta(days=7), next_week=week + timedelta(days=7),
                               hours=range(DAY_START, DAY_END), agenda=agenda)

    folder = request.args.get("folder", "all")
    if folder not in FOLDERS:
        folder = "all"
    search = request.args.get("q", "").strip()[:80]
    messages = _messages(folder, search)

    selected, tasks = None, []
    wanted = request.args.get("id", type=int)
    if wanted:
        selected = next((m for m in messages if m["source_id"] == wanted), None)
        if selected is None:                 # not in this folder or search: still open it if allowed
            where, args = _visible_sources()
            selected = query(f"""SELECT s.*, e.code AS engagement_code FROM message_sources s
                                 LEFT JOIN engagements e ON e.engagement_id = s.engagement_id
                                 WHERE s.source_id = ? AND {where}""", [wanted] + args, one=True)
            selected = _readable(selected)
            if selected is None:
                abort(404)
    elif messages:
        selected = messages[0]
    if selected is not None:
        tasks = [Task(r) for r in query(Task.SELECT + " WHERE t.source_id = ?", (selected["source_id"],))]

    return render_template("inbox/mail.html", view="mail", folders=FOLDERS, folder=folder, counts=_folder_counts(),
                           messages=messages, selected=selected, tasks=tasks, search=search,
                           agenda=agenda, upcoming=upcoming, today=today)
