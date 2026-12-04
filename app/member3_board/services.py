"""MEMBER 3 - Logic behind the dashboard: grouping, workload, conflicts, check-ins, milestones.

Kept out of routes.py so each function is small and can be tested on its own.
"""
from datetime import date, datetime, timedelta

from ..shared.db import execute, now_str, query

CHECKIN_ANSWERS = {
    "on_track": "On track",
    "blocked": "Blocked / need clarification",
    "with_client": "Waiting on the client",
    "ready_for_review": "Ready for review",
}
CHECKIN_STATUSES = ("todo", "in_progress", "pending_clarification")   # statuses where the owner should report


# ---------------- grouping (CLA: assurance by engagement, advisory by person or deadline) ----------------
def group_tasks(tasks, group_by):
    """Returns an ordered list of (label, [tasks]) with each group sorted by priority score."""
    groups = {}
    today = date.today()
    for task in tasks:
        if group_by == "person":
            label = task.owner_name or "Nobody"
        elif group_by == "deadline":
            label = _deadline_bucket(task.due_date, today)
        else:
            label = f"{task.engagement_code} · {task.client_name}" if task.engagement_code else "No engagement"
        groups.setdefault(label, []).append(task)
    for items in groups.values():
        items.sort(key=lambda t: t.priority_score, reverse=True)
    if group_by == "deadline":
        order = ["Overdue", "Today", "This week", "Later", "No deadline"]
        return [(label, groups[label]) for label in order if label in groups]
    return sorted(groups.items())


def _deadline_bucket(due_date, today):
    if not due_date:
        return "No deadline"
    due = date.fromisoformat(due_date)
    if due < today:
        return "Overdue"
    if due == today:
        return "Today"
    if due <= today + timedelta(days=7):
        return "This week"
    return "Later"


# ---------------- workload and conflicts ----------------
def workload(tasks, capacity_hours):
    """Open effort hours per owner vs weekly capacity -> can the team take more work?"""
    hours = {}
    for task in tasks:
        if task.owner_name:
            hours[task.owner_name] = hours.get(task.owner_name, 0) + (task.effort_hours or 0)
    return [{"name": name, "hours": round(total, 1), "percent": min(100, round(100 * total / capacity_hours)),
             "over": total > capacity_hours} for name, total in sorted(hours.items())]


def manager_conflicts(tasks, names):
    """Someone has rank-1 tasks from two different managers -> they cannot both be first."""
    top = {}
    for task in tasks:
        if task.manager_rank == 1 and task.owner_id and task.confirmed_by:
            top.setdefault(task.owner_id, set()).add(task.confirmed_by)
    return [{"person": names.get(owner, "?"), "managers": ", ".join(sorted(names.get(m, "?") for m in managers))}
            for owner, managers in top.items() if len(managers) > 1]


# ---------------- check-ins (every 2 days by default; daily is "too suffocating") ----------------
class CheckIn:
    @staticmethod
    def last_by_task():
        rows = query("SELECT task_id, MAX(answered_at) AS last FROM check_ins GROUP BY task_id")
        return {r["task_id"]: r["last"] for r in rows}

    @staticmethod
    def is_due(task, last_map, default_days, now=None):
        if task.status not in CHECKIN_STATUSES or not task.owner_id:
            return False
        now = now or datetime.now()
        reference = last_map.get(task.task_id) or task.confirmed_at or task.created_at
        requested = getattr(task, "checkin_requested_at", None)
        if requested and requested > (last_map.get(task.task_id) or ""):
            return True                                    # a manager asked for an update just now
        try:
            reference = datetime.strptime(reference, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return True
        return now - reference >= timedelta(days=task.check_in_days or default_days)

    @staticmethod
    def add(task_id, user_id, answer, note):
        return execute("INSERT INTO check_ins (task_id, user_id, answer, note) VALUES (?,?,?,?)",
                       (task_id, user_id, answer, note))

    @staticmethod
    def mine(user_id, limit=20):
        return query("""SELECT c.*, t.action AS task_action FROM check_ins c JOIN tasks t ON t.task_id = c.task_id
                        WHERE c.user_id = ? ORDER BY c.checkin_id DESC LIMIT ?""", (user_id, limit))

    @staticmethod
    def get(checkin_id):
        return query("SELECT * FROM check_ins WHERE checkin_id = ?", (checkin_id,), one=True)


# ---------------- milestones ----------------
class Milestone:
    @staticmethod
    def validate(form):
        title = form.get("title", "").strip()
        due = form.get("due_date", "").strip()
        if not 3 <= len(title) <= 120:
            return None, None, "Milestone title must be 3 to 120 characters."
        try:
            date.fromisoformat(due)
        except ValueError:
            return None, None, "Milestone date must be a real date."
        return title, due, None

    @staticmethod
    def get(milestone_id):
        return query("SELECT * FROM milestones WHERE milestone_id = ?", (milestone_id,), one=True)

    @staticmethod
    def add(task_id, title, due):
        execute("INSERT INTO milestones (task_id, title, due_date) VALUES (?,?,?)", (task_id, title, due))

    @staticmethod
    def edit(milestone_id, title, due):
        execute("UPDATE milestones SET title = ?, due_date = ? WHERE milestone_id = ?", (title, due, milestone_id))

    @staticmethod
    def toggle(milestone):
        execute("UPDATE milestones SET done_at = ? WHERE milestone_id = ?",
                (None if milestone["done_at"] else now_str(), milestone["milestone_id"]))

    @staticmethod
    def delete(milestone_id):
        execute("DELETE FROM milestones WHERE milestone_id = ?", (milestone_id,))

    @staticmethod
    def behind_schedule():
        """Task ids that have a milestone past its date and not done."""
        rows = query("SELECT DISTINCT task_id FROM milestones WHERE done_at IS NULL AND due_date < ?",
                     (date.today().isoformat(),))
        return {r["task_id"] for r in rows}


# ---------------- custom board lists ----------------
class BoardColumn:
    """An extra list on the board, e.g. "Waiting on bank" next to With Client.
    A card in it keeps the base status, so all the board rules still apply."""

    @staticmethod
    def all():
        return query("SELECT * FROM board_columns ORDER BY position, column_id")

    @staticmethod
    def get(column_id):
        return query("SELECT * FROM board_columns WHERE column_id = ?", (column_id,), one=True)

    @staticmethod
    def validate(form, editing_id=None):
        from ..shared.task_model import BOARD_STATUSES, STATUS_LABELS
        name = form.get("name", "").strip()
        base_status = form.get("base_status", "")
        if not 2 <= len(name) <= 40:
            return None, None, "List name must be 2 to 40 characters."
        if base_status not in BOARD_STATUSES:
            return None, None, "Choose which status the list belongs to."
        taken = {label.lower() for label in STATUS_LABELS.values()}
        clash = query("SELECT column_id FROM board_columns WHERE lower(name) = lower(?)", (name,), one=True)
        if name.lower() in taken or (clash and clash["column_id"] != editing_id):
            return None, None, f'A list called "{name}" already exists.'
        if editing_id is None and len(BoardColumn.all()) >= 12:
            return None, None, "The board already has 12 custom lists."
        return name, base_status, None

    @staticmethod
    def add(name, base_status, user_id):
        top = query("SELECT COALESCE(MAX(position), 0) AS p FROM board_columns", one=True)["p"]
        execute("INSERT INTO board_columns (name, base_status, position, created_by) VALUES (?,?,?,?)",
                (name, base_status, top + 1, user_id))

    @staticmethod
    def edit(column, name, base_status, user_id):
        execute("UPDATE board_columns SET name = ?, base_status = ? WHERE column_id = ?",
                (name, base_status, column["column_id"]))
        if base_status != column["base_status"]:
            # Cards keep their status, so they go back to the main list of that status.
            execute("UPDATE tasks SET column_id = NULL WHERE column_id = ?", (column["column_id"],))

    @staticmethod
    def move(column, direction):
        """Swap places with the neighbouring custom list under the same status."""
        siblings = [c for c in BoardColumn.all() if c["base_status"] == column["base_status"]]
        index = next(i for i, c in enumerate(siblings) if c["column_id"] == column["column_id"])
        other = index - 1 if direction == "left" else index + 1
        if 0 <= other < len(siblings):
            a, b = siblings[index], siblings[other]
            pa, pb = a["position"], b["position"]
            if pa == pb:
                pb = pa + (1 if direction == "right" else -1)
            execute("UPDATE board_columns SET position = ? WHERE column_id = ?", (pb, a["column_id"]))
            execute("UPDATE board_columns SET position = ? WHERE column_id = ?", (pa, b["column_id"]))

    @staticmethod
    def delete(column_id):
        execute("UPDATE tasks SET column_id = NULL WHERE column_id = ?", (column_id,))
        execute("DELETE FROM board_columns WHERE column_id = ?", (column_id,))

