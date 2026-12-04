"""MEMBER 4 - The Engagement class.

OOP: encapsulation. All the rules about what a valid engagement looks like live in
Engagement.validate(), and both the web form and the Excel import use it.
"""
import re
from datetime import date

from ..shared.db import execute, query

SERVICE_LINES = ["assurance", "tax", "valuation", "risk", "other"]


class Engagement:
    SELECT = """SELECT e.*, u.name AS manager_name,
                   (SELECT COUNT(*) FROM engagement_members m WHERE m.engagement_id = e.engagement_id) AS member_count,
                   (SELECT COUNT(*) FROM tasks t WHERE t.engagement_id = e.engagement_id
                        AND t.status NOT IN ('suggested','dismissed','done')) AS open_tasks
                FROM engagements e LEFT JOIN users u ON u.user_id = e.manager_id"""

    # ---------- validation (used by the form AND the Excel import) ----------
    @staticmethod
    def validate(data, editing_id=None):
        """data is a dict of raw text values. Returns (clean_dict, list_of_errors)."""
        errors = []
        code = str(data.get("code") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{2,6}-\d{2,5}", code):
            errors.append("Code must look like ENG-001 (2-6 letters, a dash, 2-5 digits).")
        else:
            clash = query("SELECT engagement_id FROM engagements WHERE code = ?", (code,), one=True)
            if clash and clash["engagement_id"] != editing_id:
                errors.append(f"Code {code} is already used.")

        client_name = str(data.get("client_name") or "").strip()
        if not 2 <= len(client_name) <= 120:
            errors.append("Client name must be 2 to 120 characters.")

        service_line = str(data.get("service_line") or "").strip().lower()
        if service_line not in SERVICE_LINES:
            errors.append("Service line must be one of: " + ", ".join(SERVICE_LINES) + ".")

        financial_year = str(data.get("financial_year") or "").strip()[:10] or None

        manager_id = data.get("manager_id")
        try:
            manager_id = int(manager_id) if manager_id not in (None, "") else None
        except (TypeError, ValueError):
            manager_id = None
        if not manager_id or not query(
                """SELECT 1 FROM users WHERE user_id = ? AND is_active = 1
                   AND role IN ('manager','associate_director','director')""", (manager_id,), one=True):
            errors.append("Choose a manager (manager, associate director or director).")

        start_date = Engagement._clean_date(data.get("start_date"), "Start date", errors)
        end_date = Engagement._clean_date(data.get("end_date"), "End date", errors)
        if start_date and end_date and end_date < start_date:
            errors.append("End date cannot be before the start date.")

        try:
            check_in_days = int(data.get("check_in_days") or 2)
            if not 1 <= check_in_days <= 14:
                raise ValueError
        except (TypeError, ValueError):
            check_in_days = 2
            errors.append("Check-in frequency must be 1 to 14 days.")

        status = str(data.get("status") or "active").strip().lower()
        if status not in ("active", "closed"):
            errors.append("Status must be active or closed.")

        return {"code": code, "client_name": client_name, "service_line": service_line,
                "financial_year": financial_year, "manager_id": manager_id, "start_date": start_date,
                "end_date": end_date, "check_in_days": check_in_days, "status": status}, errors

    @staticmethod
    def _clean_date(value, label, errors):
        if value in (None, ""):
            return None
        if hasattr(value, "isoformat"):               # Excel gives real date objects
            return value.isoformat()[:10]
        try:
            return date.fromisoformat(str(value).strip()[:10]).isoformat()
        except ValueError:
            errors.append(f"{label} must be a date like 2026-11-30.")
            return None

    # ---------- reading ----------
    @classmethod
    def list_for(cls, user, search=""):
        where, args = "1 = 1", []
        if not user.sees_all():
            where = """(e.manager_id = ? OR e.engagement_id IN
                        (SELECT engagement_id FROM engagement_members WHERE user_id = ?))"""
            args = [user.user_id, user.user_id]
        if search:
            where += " AND (e.code LIKE ? OR e.client_name LIKE ? OR e.service_line LIKE ?)"
            args += [f"%{search}%"] * 3
        return query(cls.SELECT + " WHERE " + where + " ORDER BY e.status, e.code", args)

    @classmethod
    def get(cls, engagement_id):
        return query(cls.SELECT + " WHERE e.engagement_id = ?", (engagement_id,), one=True)

    @staticmethod
    def members(engagement_id):
        return query("""SELECT u.user_id, u.name, u.role, u.email FROM engagement_members m
                        JOIN users u ON u.user_id = m.user_id WHERE m.engagement_id = ? ORDER BY u.name""",
                     (engagement_id,))

    # ---------- writing ----------
    @staticmethod
    def create(values):
        engagement_id = execute(
            """INSERT INTO engagements (code, client_name, service_line, financial_year, manager_id,
                   start_date, end_date, check_in_days, status) VALUES (?,?,?,?,?,?,?,?,?)""",
            (values["code"], values["client_name"], values["service_line"], values["financial_year"],
             values["manager_id"], values["start_date"], values["end_date"], values["check_in_days"],
             values["status"]))
        Engagement.add_member(engagement_id, values["manager_id"])      # the manager is always on the team
        return engagement_id

    @staticmethod
    def update(engagement_id, values):
        execute("""UPDATE engagements SET code = ?, client_name = ?, service_line = ?, financial_year = ?,
                       manager_id = ?, start_date = ?, end_date = ?, check_in_days = ?, status = ?
                   WHERE engagement_id = ?""",
                (values["code"], values["client_name"], values["service_line"], values["financial_year"],
                 values["manager_id"], values["start_date"], values["end_date"], values["check_in_days"],
                 values["status"], engagement_id))
        Engagement.add_member(engagement_id, values["manager_id"])

    @staticmethod
    def in_use(engagement_id):
        return query("""SELECT 1 FROM tasks WHERE engagement_id = ?
                        UNION SELECT 1 FROM message_sources WHERE engagement_id = ?""",
                     (engagement_id, engagement_id), one=True) is not None

    @staticmethod
    def delete(engagement_id):
        execute("DELETE FROM engagements WHERE engagement_id = ?", (engagement_id,))

    @staticmethod
    def add_member(engagement_id, user_id):
        execute("INSERT OR IGNORE INTO engagement_members (engagement_id, user_id) VALUES (?, ?)",
                (engagement_id, user_id))

    @staticmethod
    def remove_member(engagement_id, user_id):
        execute("DELETE FROM engagement_members WHERE engagement_id = ? AND user_id = ?", (engagement_id, user_id))
