"""MEMBER 2 - Comment and Handover classes (a Task 'owns' its comments and handovers)."""
from ..shared.db import execute, now_str, query
from ..shared.notify import notify


class Comment:
    """One message in a task's chat thread."""

    @staticmethod
    def for_task(task_id):
        return query("""SELECT c.*, u.name AS author FROM task_comments c JOIN users u ON u.user_id = c.user_id
                        WHERE c.task_id = ? ORDER BY c.comment_id""", (task_id,))

    @staticmethod
    def get(comment_id):
        return query("SELECT * FROM task_comments WHERE comment_id = ?", (comment_id,), one=True)

    @staticmethod
    def validate(body):
        body = (body or "").strip()
        if not 1 <= len(body) <= 2000:
            return None, "A comment must be 1 to 2000 characters."
        return body, None

    @staticmethod
    def add(task, user, body):
        execute("INSERT INTO task_comments (task_id, user_id, body) VALUES (?,?,?)",
                (task.task_id, user.user_id, body))
        # Tell the other people on the task (owner and current holder), not the author.
        for person in {task.owner_id, task.holder_id} - {None, user.user_id}:
            notify(person, f"{user.name} commented on: {task.action[:50]}", f"/review/task/{task.task_id}")

    @staticmethod
    def edit(comment_id, body):
        execute("UPDATE task_comments SET body = ?, edited_at = ? WHERE comment_id = ?",
                (body, now_str(), comment_id))

    @staticmethod
    def delete(comment_id):
        execute("DELETE FROM task_comments WHERE comment_id = ?", (comment_id,))


class Handover:
    """A request to pass a task's ownership to someone else. The new owner must accept."""

    SELECT = """SELECT h.*, f.name AS from_name, t2.name AS to_name, t.action AS task_action
                FROM handovers h JOIN users f ON f.user_id = h.from_user_id
                JOIN users t2 ON t2.user_id = h.to_user_id JOIN tasks t ON t.task_id = h.task_id"""

    @classmethod
    def for_task(cls, task_id):
        return query(cls.SELECT + " WHERE h.task_id = ? ORDER BY h.handover_id DESC", (task_id,))

    @classmethod
    def for_user(cls, user_id):
        return query(cls.SELECT + " WHERE h.to_user_id = ? OR h.from_user_id = ? ORDER BY h.handover_id DESC",
                     (user_id, user_id))

    @staticmethod
    def get(handover_id):
        return query("SELECT * FROM handovers WHERE handover_id = ?", (handover_id,), one=True)

    @staticmethod
    def request(task, from_user, to_user_id, reason):
        execute("INSERT INTO handovers (task_id, from_user_id, to_user_id, reason) VALUES (?,?,?,?)",
                (task.task_id, from_user.user_id, to_user_id, reason))
        notify(to_user_id, f"{from_user.name} wants to hand over to you: {task.action[:50]}", "/review/handovers")

    @staticmethod
    def decide(handover_id, status):
        execute("UPDATE handovers SET status = ?, decided_at = ? WHERE handover_id = ?",
                (status, now_str(), handover_id))
