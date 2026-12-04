"""Rebuild the database with demo data:  python seed.py

All names, clients and emails here are made up for testing.
Everyone's password is: password123
"""
from datetime import date, datetime, timedelta

from werkzeug.security import generate_password_hash

from app import create_app
from app.shared.db import execute, init_db


def _day(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


def _stamp(days_ago, hour=9):
    return (datetime.now() - timedelta(days=days_ago)).replace(hour=hour, minute=0, second=0).strftime("%Y-%m-%d %H:%M:%S")


def seed(app=None):
    app = app or create_app()
    with app.app_context():
        init_db()
        password = generate_password_hash("password123")

        users = [  # (name, email, role)
            ("Dana Wong", "dana.wong@cla.test", "director"),
            ("Aaron Teo", "aaron.teo@cla.test", "associate_director"),
            ("Mei Lim", "mei.lim@cla.test", "manager"),
            ("Arjun Rao", "arjun.rao@cla.test", "manager"),
            ("Sam Koh", "sam.koh@cla.test", "senior_associate"),
            ("Aly Tan", "aly.tan@cla.test", "associate"),
            ("Ian Goh", "ian.goh@cla.test", "intern"),
            ("Ada Ng", "ada.ng@cla.test", "admin"),
        ]
        uid = {}
        for name, email, role in users:
            uid[name.split()[0]] = execute(
                "INSERT INTO users (name, email, password_hash, role) VALUES (?,?,?,?)", (name, email, password, role))

        engagements = [  # code, client, line, manager, members
            ("ENG-001", "Northwind Trading Pte Ltd", "assurance", "Mei", ["Mei", "Sam", "Aly", "Ian"]),
            ("ENG-002", "Bluepeak Logistics Pte Ltd", "assurance", "Arjun", ["Arjun", "Sam", "Aly"]),
            ("VAL-010", "Harbourline Foods Pte Ltd", "valuation", "Mei", ["Mei", "Sam"]),
        ]
        eid = {}
        for code, client, line, manager, members in engagements:
            eid[code] = execute(
                """INSERT INTO engagements (code, client_name, service_line, financial_year, manager_id,
                       start_date, end_date, check_in_days) VALUES (?,?,?,?,?,?,?,2)""",
                (code, client, line, "FY2026", uid[manager], _day(-20), _day(60)))
            for member in members:
                execute("INSERT INTO engagement_members (engagement_id, user_id) VALUES (?,?)", (eid[code], uid[member]))

        for term, label in [("Northwind", "CLIENT"), ("Bluepeak", "CLIENT"), ("Harbourline", "CLIENT"),
                            ("Project Falcon", "PROJECT")]:
            execute("INSERT INTO redaction_rules (term, label, created_by) VALUES (?,?,?)", (term, label, uid["Mei"]))

        tasks = [
            # engagement, action, owner, holder, status, due, effort, rank, confirmed_by, requested_by, days_old, extra
            ("ENG-001", "Prepare lead schedule for trade receivables", "Aly", "Aly", "in_progress", 1, 6, 1, "Mei", "Mei Lim", 4, {}),
            ("ENG-002", "Test a sample of 25 purchase invoices", "Aly", "Aly", "todo", 2, 8, 1, "Arjun", "Arjun Rao", 3, {}),
            ("ENG-001", "Obtain signed management representation letter", "Sam", None, "with_client", 5, 1, None, "Mei", "Mei Lim", 6, {}),
            ("ENG-001", "Roll forward the fixed asset register", "Ian", "Mei", "with_reviewer", 3, 4, 3, "Mei", "Mei Lim", 5,
             {"review_link": "https://example.com/workpapers/far-rollforward.xlsx"}),
            ("VAL-010", "Draft section 3 of the valuation report", "Sam", "Sam", "pending_clarification", -1, 5, 2, "Mei", "Mei Lim", 8, {}),
            ("ENG-002", "Update the audit planning memo", "Sam", "Sam", "todo", 9, 3, None, "Arjun", "Arjun Rao", 2, {}),
            ("ENG-001", "Reply to the client query on revenue cut-off", "Mei", "Mei", "todo", 1, 1, None, "Mei", "Aly Tan", 1, {}),
            ("ENG-002", "Send engagement letter for signature", "Sam", None, "done", -3, 1, None, "Arjun", "Arjun Rao", 9,
             {"completed_at": _stamp(2)}),
        ]
        task_ids = []
        for code, action, owner, holder, status, due, effort, rank, confirmer, requester, old, extra in tasks:
            fields = {"engagement_id": eid[code], "action": action, "owner_id": uid[owner],
                      "holder_id": uid[holder] if holder else None, "status": status, "due_date": _day(due),
                      "effort_hours": effort, "manager_rank": rank, "confirmed_by": uid[confirmer],
                      "confirmed_at": _stamp(old), "requested_by": requester, "confidence": 1.0,
                      "created_by": uid[confirmer], "created_at": _stamp(old), **extra}
            task_ids.append(execute(
                f"INSERT INTO tasks ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})", list(fields.values())))

        first = task_ids[0]
        execute("INSERT INTO milestones (task_id, title, due_date, done_at) VALUES (?,?,?,?)",
                (first, "Get aged listing from client", _day(-2), _stamp(2)))
        execute("INSERT INTO milestones (task_id, title, due_date) VALUES (?,?,?)",
                (first, "Agree listing to the general ledger", _day(-1)))
        execute("INSERT INTO milestones (task_id, title, due_date) VALUES (?,?,?)",
                (first, "Send schedule for review", _day(1)))
        execute("INSERT INTO task_comments (task_id, user_id, body) VALUES (?,?,?)",
                (first, uid["Aly"], "Aged listing received. Two balances do not agree to the ledger, checking now."))
        execute("INSERT INTO task_comments (task_id, user_id, body) VALUES (?,?,?)",
                (first, uid["Mei"], "Thanks. Flag anything over materiality to me today."))
        execute("INSERT INTO check_ins (task_id, user_id, answer, note, answered_at) VALUES (?,?,?,?,?)",
                (task_ids[5], uid["Sam"], "on_track", "Starting tomorrow",
                 (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")))
        execute("INSERT INTO notifications (user_id, message, link) VALUES (?,?,?)",
                (uid["Aly"], "Welcome to Task Hub. Open Check-ins to update your tasks.", "/board/checkins"))
    print("Database ready with demo data. Log in with mei.lim@cla.test / password123")


if __name__ == "__main__":
    seed()
