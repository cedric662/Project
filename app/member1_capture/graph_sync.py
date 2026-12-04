"""MEMBER 1 - Direct Microsoft sync for everyone who signed in with Microsoft (Entra) on the Settings page.

Each connected person's own Inbox and Calendar are read through Microsoft Graph. This replaces the
Power Automate + Excel route for them: as soon as the Power Automate mailbox owner signs in, the
Excel files are skipped (see capture_routes.sync_everything).
"""
from datetime import datetime, timedelta, timezone

from ..member3_board.meetings import CalendarExcelImporter
from ..shared import microsoft
from ..shared.db import query
from ..shared.microsoft import GraphClient, GraphError
from .connectors import GraphMailConnector
from .pipeline import run_sync


def connected_user_ids():
    if not microsoft.is_configured():
        return set()
    return {r["user_id"] for r in query("SELECT user_id FROM ms_accounts")}


class GraphCalendarImporter(CalendarExcelImporter):
    """Same saving rules as the Power Automate calendar file, but reads the person's calendar directly."""
    DAYS_BACK, DAYS_AHEAD = 7, 30

    def __init__(self, client):
        super().__init__(path=None, user_id=client.user_id)
        self.client = client

    def run(self):
        now = datetime.now(timezone.utc)
        url = ("/me/calendarView?startDateTime={}&endDateTime={}&$top=100"
               "&$select=id,subject,start,end,location,organizer,attendees,body,isCancelled,onlineMeeting"
               ).format((now - timedelta(days=self.DAYS_BACK)).strftime("%Y-%m-%dT%H:%M:%S"),
                        (now + timedelta(days=self.DAYS_AHEAD)).strftime("%Y-%m-%dT%H:%M:%S"))
        events, _ = self.client.get_pages(url, {"Prefer": 'outlook.timezone="UTC"'}, max_pages=3)
        for event in events:
            data = {
                "action": "deleted" if event.get("isCancelled") else "updated",
                "subject": event.get("subject") or "",
                "start": (event.get("start") or {}).get("dateTime"),
                "end": (event.get("end") or {}).get("dateTime"),
                "location": (event.get("location") or {}).get("displayName") or "",
                "organizer": ((event.get("organizer") or {}).get("emailAddress") or {}).get("address", ""),
                "attendees": "; ".join(((a.get("emailAddress") or {}).get("address") or "")
                                       for a in event.get("attendees") or []),
                "body": (event.get("body") or {}).get("content", ""),
            }
            link = (event.get("onlineMeeting") or {}).get("joinUrl") or self._find_link(data)
            if event.get("id"):
                self._save(event["id"], data, link)
        return self.summary


def sync_microsoft_accounts():
    """Sync every connected person's Inbox and Calendar.
    Returns ([(label, mail summary)], calendar summary, errors)."""
    results, calendar, errors = [], {"added": 0, "updated": 0, "cancelled": 0, "unchanged": 0}, []
    if not microsoft.is_configured():
        return results, calendar, errors
    for account in query("""SELECT a.*, u.name FROM ms_accounts a JOIN users u ON u.user_id = a.user_id
                            WHERE u.is_active = 1"""):
        client = GraphClient(account["user_id"], account)
        try:
            results.append((f"{account['name']}'s Outlook", run_sync(GraphMailConnector(client), account["user_id"])))
            summary = GraphCalendarImporter(client).run()
            for key in calendar:
                calendar[key] += summary[key]
        except GraphError as problem:
            errors.append(f"{account['name']}'s Microsoft sync: {problem}")
    return results, calendar, errors
