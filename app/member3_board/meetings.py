"""MEMBER 3 - Meeting rooms: the status brief for a client meeting (CLA: "updates before client meetings").

A meeting room = one meeting + the project it is about. Open it before or during the call (pop it out
next to the Teams / Zoom window) and the brief is already there: what is open, overdue, waiting on the
client, blocked, and what got done since last time. No chasing people for updates first.

Meetings come from two places:
  - Outlook Calendar, through a Power Automate flow that writes each added / changed / deleted event
    into an Excel file (CalendarExcelImporter below). No Microsoft app registration needed.
  - Made by hand on the Meetings page (CRUD), with a Teams or Zoom link pasted in.
"""
import html
import os
import re
from datetime import date, datetime, timedelta, timezone

from ..shared.db import execute, now_str, query
from ..shared.task_model import Task

JOIN_LINK = re.compile(r"https://(?:teams\.microsoft\.com/l/meetup-join/|teams\.live\.com/meet/|[\w.-]*zoom\.us/(?:j|my)/)"
                       r"[^\s\"'<>]+", re.I)


def _excel_unescape(text):
    text = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), text or "")
    text = re.sub("[\u200b-\u200d\ufeff]", "", text)       # Outlook puts invisible characters in empty fields
    return text.replace("\r\n", "\n").replace("\r", "\n")


def to_local(value):
    """Power Automate gives UTC like 2026-11-27T02:00:00Z (or with no zone, which Outlook means as UTC).
    Excel may give a real datetime. Returns local 'YYYY-MM-DD HH:MM:SS' or None."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value or "").strip()
    if not text:
        return None
    text = re.sub(r"(\.\d+)", "", text).replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


class Meeting:
    FIELDS = ("subject", "start_at", "end_at", "location", "join_url", "engagement_id", "agenda")

    def __init__(self, row):
        for key in row.keys():
            setattr(self, key, row[key])

    # ---------------- reading ----------------
    SELECT = """SELECT m.*, e.code AS engagement_code, e.client_name FROM meetings m
                LEFT JOIN engagements e ON e.engagement_id = m.engagement_id"""

    @classmethod
    def get(cls, meeting_id):
        row = query(cls.SELECT + " WHERE m.meeting_id = ?", (meeting_id,), one=True)
        return cls(row) if row else None

    @classmethod
    def list_for(cls, user, start, end, include_cancelled=False):
        rows = query(cls.SELECT + " WHERE m.start_at >= ? AND m.start_at < ?"
                     + ("" if include_cancelled else " AND m.cancelled = 0") + " ORDER BY m.start_at",
                     (start, end))
        return [m for m in (cls(r) for r in rows) if m.can_be_seen_by(user)]

    def can_be_seen_by(self, user):
        if user.sees_all() or self.created_by == user.user_id:
            return True
        people = f"{self.organizer or ''} {self.attendees or ''}".lower()
        if user.email and user.email.lower() in people:
            return True
        if self.engagement_id:
            return bool(query("""SELECT 1 FROM engagement_members WHERE engagement_id = ? AND user_id = ?
                                 UNION SELECT 1 FROM engagements WHERE engagement_id = ? AND manager_id = ?""",
                              (self.engagement_id, user.user_id, self.engagement_id, user.user_id), one=True))
        return False

    def can_be_edited_by(self, user):
        return self.created_by == user.user_id or user.can_review()

    @property
    def is_online(self):
        return bool(self.join_url)

    @property
    def when(self):
        start = datetime.strptime(self.start_at, "%Y-%m-%d %H:%M:%S")
        end = datetime.strptime(self.end_at, "%Y-%m-%d %H:%M:%S") if self.end_at else None
        return f"{start:%a %d %b, %H:%M}" + (f" to {end:%H:%M}" if end else "")

    def minutes_until(self, now=None):
        now = now or datetime.now()
        return (datetime.strptime(self.start_at, "%Y-%m-%d %H:%M:%S") - now).total_seconds() / 60

    # ---------------- CRUD ----------------
    @staticmethod
    def validate(form):
        """Returns (clean values, error)."""
        subject = form.get("subject", "").strip()
        if not 3 <= len(subject) <= 200:
            return None, "Subject must be 3 to 200 characters."
        try:
            start = datetime.strptime(form.get("start_at", "").strip(), "%Y-%m-%dT%H:%M")
        except ValueError:
            return None, "Give a start date and time."
        end = None
        if form.get("end_at", "").strip():
            try:
                end = datetime.strptime(form["end_at"].strip(), "%Y-%m-%dT%H:%M")
            except ValueError:
                return None, "The end time is not a valid date and time."
            if end <= start:
                return None, "The meeting must end after it starts."
        link = form.get("join_url", "").strip()
        if link and not re.match(r"^https://", link):
            return None, "The Teams or Zoom link must start with https://"
        engagement = form.get("engagement_id", "").strip()
        values = {
            "subject": subject, "start_at": start.strftime("%Y-%m-%d %H:%M:%S"),
            "end_at": end.strftime("%Y-%m-%d %H:%M:%S") if end else None,
            "location": form.get("location", "").strip()[:200] or None, "join_url": link or None,
            "engagement_id": int(engagement) if engagement.isdigit() else None,
            "agenda": form.get("agenda", "").strip()[:4000] or None,
        }
        return values, None

    @staticmethod
    def create(values, user_id):
        return execute("""INSERT INTO meetings (subject, start_at, end_at, location, join_url, engagement_id, agenda,
                          source, created_by) VALUES (?,?,?,?,?,?,?, 'manual', ?)""",
                       tuple(values[f] for f in Meeting.FIELDS) + (user_id,))

    def update(self, values):
        if self.source == "outlook":                      # Outlook owns the time and title; we own the rest
            values = {k: v for k, v in values.items() if k in ("engagement_id", "agenda", "join_url", "location")}
        sets = ", ".join(f"{k} = ?" for k in values)
        execute(f"UPDATE meetings SET {sets}, updated_at = ? WHERE meeting_id = ?",
                tuple(values.values()) + (now_str(), self.meeting_id))

    def delete(self):
        if self.source == "outlook":                      # it would just come back on the next sync
            execute("UPDATE meetings SET cancelled = 1, updated_at = ? WHERE meeting_id = ?", (now_str(), self.meeting_id))
        else:
            execute("DELETE FROM meetings WHERE meeting_id = ?", (self.meeting_id,))

    # ---------------- the brief ----------------
    def brief(self, user):
        """Everything worth saying in this meeting, about this meeting's project."""
        if not self.engagement_id:
            return None
        tasks = [t for t in Task.list_visible(user, engagement_id=self.engagement_id)
                 if t.status not in ("suggested", "dismissed")]
        open_tasks = [t for t in tasks if t.is_open]
        since = (datetime.strptime(self.start_at, "%Y-%m-%d %H:%M:%S") - timedelta(days=7)).strftime("%Y-%m-%d")
        meeting_day = self.start_at[:10]
        week_after = (date.fromisoformat(meeting_day) + timedelta(days=7)).isoformat()
        checkins = {r["task_id"]: r for r in query(
            """SELECT c.task_id, c.answer, c.note, c.answered_at FROM check_ins c
               JOIN (SELECT task_id, MAX(answered_at) AS last FROM check_ins GROUP BY task_id) x
                 ON x.task_id = c.task_id AND x.last = c.answered_at""")}
        previous = query("""SELECT start_at FROM meetings WHERE engagement_id = ? AND start_at < ? AND cancelled = 0
                            ORDER BY start_at DESC LIMIT 1""", (self.engagement_id, self.start_at), one=True)
        if previous:
            since = previous["start_at"][:10]
        return {
            "open": len(open_tasks),
            "overdue": sorted([t for t in open_tasks if t.is_overdue], key=lambda t: t.due_date),
            "client_questions": [t for t in open_tasks if t.status in ("with_client", "pending_clarification")],
            "blocked": [t for t in open_tasks if checkins.get(t.task_id) and checkins[t.task_id]["answer"] == "blocked"],
            "due_soon": sorted([t for t in open_tasks if t.due_date and meeting_day <= t.due_date <= week_after],
                               key=lambda t: t.due_date),
            "done_since": [t for t in tasks if t.status == "done" and (t.completed_at or "")[:10] >= since],
            "since": since, "since_label": "last meeting" if previous else "the last 7 days",
            "checkins": checkins,
        }


def guess_engagement(text):
    """'ENG-001 status call with Harbour Foods' -> the ENG-001 engagement id (code first, then client name)."""
    text = (text or "").lower()
    rows = query("SELECT engagement_id, code, client_name FROM engagements WHERE status = 'active'")
    for row in rows:
        if row["code"].lower() in text:
            return row["engagement_id"]
    for row in rows:
        if len(row["client_name"]) >= 4 and row["client_name"].lower() in text:
            return row["engagement_id"]
    return None


class CalendarExcelImporter:
    """Reads the Excel file that the Power Automate flow fills from Outlook Calendar.

    Flow: "When an event is added, updated or deleted (V3)" -> "Add a row into a table".
    Columns (header row, any order, case ignored):
        EventId, Action, Subject, Start, End, Location, Organizer, Attendees, Body
    One row per change, so the same event can appear many times: the LAST row wins.
    Action = added / updated / deleted.  The Teams or Zoom link is found in Location or Body.
    """
    REQUIRED = {"eventid", "subject", "start"}
    ALIASES = {"id": "eventid", "event id": "eventid", "actiontype": "action", "action type": "action",
               "starttime": "start", "start time": "start", "endtime": "end", "end time": "end",
               "requiredattendees": "attendees", "required attendees": "attendees"}

    def __init__(self, path, user_id):
        self.path, self.user_id = path, user_id
        self.errors = []
        self.summary = {"added": 0, "updated": 0, "cancelled": 0, "unchanged": 0}

    def run(self):
        from openpyxl import load_workbook
        if not self.path or not os.path.isfile(self.path):
            self.errors.append(f"Calendar Excel file not found: {self.path}")
            return self.summary
        try:
            rows = list(load_workbook(self.path, read_only=True, data_only=True).active.iter_rows(values_only=True))
        except Exception as error:
            self.errors.append(f"{os.path.basename(self.path)}: could not open ({error}). Close it in Excel and try again.")
            return self.summary
        if not rows:
            return self.summary
        headers = []
        for cell in rows[0]:
            key = str(cell or "").strip().lower()
            headers.append(self.ALIASES.get(key, key.replace(" ", "")))
        missing = self.REQUIRED - set(headers)
        if missing:
            self.errors.append(f"Calendar file is missing column(s): {', '.join(sorted(missing))}.")
            return self.summary
        latest, links = {}, {}
        for row in rows[1:]:
            data = dict(zip(headers, row))
            event_id = str(data.get("eventid") or "").strip()
            if event_id:
                latest[event_id] = data                    # later rows replace earlier ones
                link = self._find_link(data)
                if link:
                    links[event_id] = link                 # an update without the body keeps the earlier link
        for event_id, data in latest.items():
            self._save(event_id, data, links.get(event_id))
        return self.summary

    @staticmethod
    def _find_link(data):
        location = _excel_unescape(str(data.get("location") or ""))
        body = html.unescape(_excel_unescape(str(data.get("body") or "")))
        found = JOIN_LINK.search(location) or JOIN_LINK.search(body)
        return found.group(0) if found else None

    def _save(self, event_id, data, link=None):
        action = str(data.get("action") or "").strip().lower()
        existing = query("SELECT * FROM meetings WHERE external_id = ?", (event_id,), one=True)
        if action == "deleted":
            if existing and not existing["cancelled"]:
                execute("UPDATE meetings SET cancelled = 1, updated_at = ? WHERE meeting_id = ?",
                        (now_str(), existing["meeting_id"]))
                self.summary["cancelled"] += 1
            return
        start = to_local(data.get("start"))
        if not start:
            self.errors.append(f"Event '{data.get('subject')}': start time not understood.")
            return
        subject = _excel_unescape(str(data.get("subject") or "")).strip() or "(no subject)"
        location = _excel_unescape(str(data.get("location") or "")).strip()
        values = {
            "subject": subject[:200], "start_at": start, "end_at": to_local(data.get("end")),
            "location": location[:200] or None, "join_url": link,
            "organizer": _excel_unescape(str(data.get("organizer") or "")).strip()[:300] or None,
            "attendees": _excel_unescape(str(data.get("attendees") or "")).strip()[:2000] or None,
        }
        if existing is None:
            execute("""INSERT INTO meetings (external_id, subject, start_at, end_at, location, join_url, organizer,
                       attendees, engagement_id, source, created_by) VALUES (?,?,?,?,?,?,?,?,?, 'outlook', ?)""",
                    (event_id, values["subject"], values["start_at"], values["end_at"], values["location"],
                     values["join_url"], values["organizer"], values["attendees"], guess_engagement(subject),
                     self.user_id))
            self.summary["added"] += 1
            return
        changed = {k: v for k, v in values.items() if existing[k] != v and not (k == "join_url" and not v)}
        if existing["cancelled"]:
            changed["cancelled"] = 0
        if not changed:
            self.summary["unchanged"] += 1
            return
        sets = ", ".join(f"{k} = ?" for k in changed)
        execute(f"UPDATE meetings SET {sets}, updated_at = ? WHERE meeting_id = ?",
                tuple(changed.values()) + (now_str(), existing["meeting_id"]))
        self.summary["updated"] += 1


def meetings_starting_soon(user, minutes):
    """Meeting rooms this user can see that start within `minutes` (for the pop-up)."""
    now = datetime.now()
    rows = Meeting.list_for(user, now.strftime("%Y-%m-%d %H:%M:%S"),
                            (now + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S"))
    return [{"id": f"room-{m.meeting_id}", "subject": m.subject, "minutes": max(0, round(m.minutes_until(now))),
             "meeting_id": m.meeting_id} for m in rows]
