"""The Task class. Tasks are shared by all four members:
   Member 1 creates them (status 'suggested'), Member 2 confirms them,
   Member 3 moves them across the board, Member 4 exports them.

OOP: encapsulation. Nobody writes `UPDATE tasks SET status=...` directly.
They call task.move_to(), which enforces the rules and writes the audit trail.
"""
from datetime import date, datetime

from .db import execute, now_str, query
from .notify import notify

BOARD_STATUSES = ["todo", "in_progress", "pending_clarification", "with_client", "with_reviewer", "done"]
OPEN_STATUSES = BOARD_STATUSES[:-1]
STATUS_LABELS = {
    "suggested": "Suggested",
    "dismissed": "Dismissed",
    "todo": "To Do",
    "in_progress": "In Progress",
    "pending_clarification": "Pending Clarification",
    "with_client": "With Client",
    "with_reviewer": "With Reviewer",
    "done": "Done",
}
FLAG_LABELS = {
    "no_owner": "No owner",
    "no_due_date": "No deadline",
    "vague_action": "Vague",
    "low_confidence": "Low confidence",
}

# Priority score weights (sum to 1). Our own starting values - tune with CLA.
W_URGENCY, W_RANK, W_CHASED, W_AGE = 0.45, 0.25, 0.20, 0.10

# Columns that task.update() is allowed to change.
_EDITABLE = {"action", "owner_id", "holder_id", "engagement_id", "due_date", "effort_hours",
             "manager_rank", "status", "review_link", "last_chased_at", "confirmed_by",
             "confirmed_at", "dismiss_reason", "completed_at", "flags", "requested_by",
             "column_id", "checkin_requested_at"}


class TaskRuleError(Exception):
    """Raised when a move breaks a business rule. The message is shown to the user."""


def _parse_dt(text):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except (TypeError, ValueError):
            pass
    return None


class Task:
    # Other modules can register a function here to run after a task changes
    # (Member 3 uses it to keep the Outlook Calendar event in step with the task).
    after_update_hooks = []

    SELECT = """
        SELECT t.*, o.name AS owner_name, h.name AS holder_name,
               e.code AS engagement_code, e.client_name AS client_name,
               e.manager_id AS engagement_manager_id, e.check_in_days AS check_in_days,
               e.service_line AS service_line
        FROM tasks t
        LEFT JOIN users o ON o.user_id = t.owner_id
        LEFT JOIN users h ON h.user_id = t.holder_id
        LEFT JOIN engagements e ON e.engagement_id = t.engagement_id
    """

    def __init__(self, row):
        self.__dict__.update(dict(row))     # every column becomes an attribute: task.action, task.due_date ...

    # ---------- reading ----------
    @classmethod
    def get(cls, task_id):
        row = query(cls.SELECT + " WHERE t.task_id = ?", (task_id,), one=True)
        return cls(row) if row else None

    @staticmethod
    def _visible_clause(user):
        """SQL that limits tasks to what this user may see (engagement-team access)."""
        if user.sees_all():
            return "1 = 1", []
        if user.is_admin():
            return "1 = 0", []
        sql = """(t.owner_id = ? OR t.holder_id = ? OR t.created_by = ?
                  OR t.engagement_id IN (SELECT engagement_id FROM engagement_members WHERE user_id = ?)
                  OR t.engagement_id IN (SELECT engagement_id FROM engagements WHERE manager_id = ?)"""
        args = [user.user_id] * 5
        if user.can_review():
            sql += " OR t.engagement_id IS NULL"     # untagged suggestions wait for any manager
        return sql + ")", args

    @classmethod
    def list_visible(cls, user, statuses=None, engagement_id=None, owner_id=None):
        where, args = cls._visible_clause(user)
        if statuses:
            where += " AND t.status IN (%s)" % ",".join("?" * len(statuses))
            args += list(statuses)
        if engagement_id:
            where += " AND t.engagement_id = ?"
            args.append(engagement_id)
        if owner_id:
            where += " AND t.owner_id = ?"
            args.append(owner_id)
        rows = query(cls.SELECT + " WHERE " + where + " ORDER BY t.due_date IS NULL, t.due_date", args)
        return [cls(r) for r in rows]

    def can_be_seen_by(self, user):
        where, args = self._visible_clause(user)
        return query("SELECT 1 FROM tasks t WHERE t.task_id = ? AND " + where,
                     [self.task_id] + args, one=True) is not None

    def can_be_edited_by(self, user):
        return user.can_review() or user.user_id in (self.owner_id, self.holder_id, self.created_by)

    # ---------- small helpers for templates ----------
    @property
    def status_label(self):
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def flag_list(self):
        return [f for f in (self.flags or "").split(",") if f]

    @property
    def is_open(self):
        return self.status in OPEN_STATUSES

    @property
    def is_overdue(self):
        return bool(self.is_open and self.due_date and self.due_date < date.today().isoformat())

    @property
    def holder_display(self):
        if self.status == "with_client":
            return "Client"
        return self.holder_name or self.owner_name or "Nobody yet"

    # ---------- priority score (objective criteria CLA asked for) ----------
    def priority_breakdown(self, now=None):
        now = now or datetime.now()
        # Urgency: slack = hours until the deadline (6pm that day) minus hours of work still needed.
        urgency = 0.0
        due = _parse_dt(self.due_date)
        if due:
            hours_left = (due.replace(hour=18) - now).total_seconds() / 3600
            slack = hours_left - (self.effort_hours or 0)
            urgency = 1.0 if slack <= 0 else max(0.0, 1 - slack / 72)
        rank = (6 - self.manager_rank) / 5 if self.manager_rank else 0.0      # rank 1 -> 1.0, rank 5 -> 0.2
        chased_at = _parse_dt(self.last_chased_at)
        chased = 1.0 if chased_at and (now - chased_at).total_seconds() < 24 * 3600 else 0.0
        created = _parse_dt(self.created_at) or now
        age = min(1.0, max(0.0, (now - created).days / 7))
        score = 100 * (W_URGENCY * urgency + W_RANK * rank + W_CHASED * chased + W_AGE * age)
        return {"urgency": round(urgency, 2), "rank": round(rank, 2), "chased": chased,
                "age": round(age, 2), "score": round(score)}

    @property
    def priority_score(self):
        return self.priority_breakdown()["score"]

    # ---------- writing ----------
    @staticmethod
    def create(**fields):
        columns = ", ".join(fields)
        marks = ", ".join("?" * len(fields))
        return execute(f"INSERT INTO tasks ({columns}) VALUES ({marks})", list(fields.values()))

    def update(self, user_id, **changes):
        """Change columns and write one task_history row per real change."""
        for field, new in changes.items():
            if field not in _EDITABLE:
                raise ValueError(f"{field} cannot be edited")
            old = getattr(self, field, None)
            if str(old if old is not None else "") == str(new if new is not None else ""):
                continue
            execute(f"UPDATE tasks SET {field} = ? WHERE task_id = ?", (new, self.task_id))
            execute("INSERT INTO task_history (task_id, user_id, field, old_value, new_value) VALUES (?,?,?,?,?)",
                    (self.task_id, user_id, field, old, new))
            setattr(self, field, new)
        for hook in Task.after_update_hooks:
            hook(self, set(changes))

    def move_to(self, user, new_status, review_link=None, reviewer_id=None, column_id=None):
        """The only way a task changes status or list on the board. Enforces CLA's rules.
        column_id = a custom list (board_columns) whose base_status must equal new_status; None = the main list."""
        if self.status in ("suggested", "dismissed"):
            raise TaskRuleError("This task must be confirmed in the review queue first.")
        if new_status not in BOARD_STATUSES:
            raise TaskRuleError("Unknown status.")
        if column_id is not None:
            column = query("SELECT base_status FROM board_columns WHERE column_id = ?", (column_id,), one=True)
            if column is None or column["base_status"] != new_status:
                raise TaskRuleError("That list does not exist any more. Refresh the board.")
        if new_status == self.status:
            if column_id != self.column_id:
                self.update(user.user_id, column_id=column_id)      # same status, different list
            return
        changes = {"status": new_status, "completed_at": None, "column_id": column_id}

        if new_status == "with_reviewer":
            # Review gate: you cannot say "ready for review" without attaching the work.
            link = (review_link or self.review_link or "").strip()
            if not link:
                raise TaskRuleError("Attach your work or a link before sending for review.")
            changes["review_link"] = link
            changes["holder_id"] = reviewer_id or self.engagement_manager_id or self.confirmed_by
        elif new_status == "done":
            if not user.can_close():
                raise TaskRuleError("Only a manager or associate director can close a task.")
            changes["completed_at"] = now_str()
            changes["holder_id"] = None
        elif new_status == "with_client":
            changes["holder_id"] = None
        else:
            changes["holder_id"] = self.owner_id

        old_holder = self.holder_id
        self.update(user.user_id, **changes)
        link = f"/review/task/{self.task_id}"
        if self.holder_id and self.holder_id != old_holder and self.holder_id != user.user_id:
            notify(self.holder_id, f"{user.name} passed you: {self.action[:60]} ({STATUS_LABELS[new_status]})", link)
        if new_status == "done" and self.owner_id and self.owner_id != user.user_id:
            notify(self.owner_id, f"{user.name} closed: {self.action[:60]}", link)
