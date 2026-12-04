"""MEMBER 3 - Automatic in-app reminders (pop-ups, not emails - CLA said more email adds to the overload).

run_due_reminders(user) is called every time the browser asks for unread notifications (every 30 s),
so reminders appear while the user has the site open. reminder_log makes sure each reminder is
created only once per task per day.
"""
from datetime import date, timedelta

from flask import current_app

from ..shared.db import get_db
from ..shared.notify import notify
from ..shared.task_model import OPEN_STATUSES, Task
from .services import CheckIn


def run_due_reminders(user):
    today = date.today()
    tomorrow = (today + timedelta(days=1)).isoformat()
    today = today.isoformat()
    last = CheckIn.last_by_task()
    days = current_app.config["CHECK_IN_DAYS"]
    created = 0
    for task in Task.list_visible(user, statuses=OPEN_STATUSES, owner_id=user.user_id):
        link = f"/review/task/{task.task_id}"
        if task.due_date == tomorrow:
            created += _once(task, "due_tomorrow", today, user, f"Due tomorrow: {task.action[:60]}", link)
        elif task.due_date == today:
            created += _once(task, "due_today", today, user, f"Due today: {task.action[:60]}", link)
        elif task.is_overdue:
            created += _once(task, "overdue", today, user, f"Overdue since {task.due_date}: {task.action[:60]}", link)
        if CheckIn.is_due(task, last, days):
            created += _once(task, "checkin", today, user, f"Check-in needed: {task.action[:60]}", "/board/checkins")
    return created


def _once(task, kind, day, user, message, link):
    """Insert into reminder_log; only notify if the row was new (not already sent today)."""
    db = get_db()
    cursor = db.execute("INSERT OR IGNORE INTO reminder_log (task_id, kind, day) VALUES (?,?,?)",
                        (task.task_id, kind, day))
    db.commit()
    if cursor.rowcount:
        notify(user.user_id, message, link)
        return 1
    return 0
