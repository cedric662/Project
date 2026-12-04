"""MEMBER 3 - Weekly progress report for managers.

What is left this week, what is late, what got done, and how far along each task is.
Shown as a page and exported as Excel or PDF (for the weekly meeting or to email on).

Progress of a task:
  - it has milestones  -> % of milestones ticked off
  - no milestones      -> an estimate from its status (to do 0%, in progress 50%, with reviewer 80% ...)
"""
import io
from datetime import date, datetime, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from ..shared.db import query
from ..shared.task_model import Task
from .services import CHECKIN_ANSWERS

OPEN = ("todo", "in_progress", "pending_clarification", "with_client", "with_reviewer")
STATUS_PROGRESS = {"todo": 0, "pending_clarification": 25, "in_progress": 50, "with_client": 60,
                   "with_reviewer": 80, "done": 100}


class WeeklyReport:
    """Everything the user can see, for the week (Monday to Sunday) that contains `day`."""

    def __init__(self, user, day=None, capacity_hours=40):
        day = day or date.today()
        self.user = user
        self.start = day - timedelta(days=day.weekday())          # Monday
        self.end = self.start + timedelta(days=6)                  # Sunday
        self.today = date.today()
        self.capacity = capacity_hours
        self._build()

    # ---------------- data ----------------
    def _build(self):
        start, end = self.start.isoformat(), self.end.isoformat()
        tasks = [t for t in Task.list_visible(self.user) if t.status not in ("suggested", "dismissed")]
        milestones = self._milestones([t.task_id for t in tasks])
        checkins = self._latest_checkins()

        self.rows = []
        for t in tasks:
            done_on = (t.completed_at or "")[:10]
            row = {
                "task": t, "id": t.task_id, "action": t.action, "engagement": t.engagement_code or "",
                "owner": t.owner_name or "Nobody", "holder": t.holder_display or "", "status": t.status_label,
                "due": t.due_date or "", "progress": self._progress(t, milestones.get(t.task_id)),
                "milestones": self._milestone_text(milestones.get(t.task_id)),
                "checkin": checkins.get(t.task_id), "done_on": done_on,
                "days_late": (self.today - date.fromisoformat(t.due_date)).days if t.is_overdue else 0,
                "hours": t.effort_hours or 0, "is_open": t.status in OPEN,
            }
            self.rows.append(row)

        self.left = sorted([r for r in self.rows if r["is_open"] and r["due"] and r["due"] <= end],
                           key=lambda r: r["due"])                 # overdue + due by Sunday
        self.done = sorted([r for r in self.rows if r["done_on"] and start <= r["done_on"] <= end],
                           key=lambda r: r["done_on"])
        self.overdue = [r for r in self.left if r["days_late"] > 0]
        self.no_date = [r for r in self.rows if r["is_open"] and not r["due"]]
        self.later = [r for r in self.rows if r["is_open"] and r["due"] and r["due"] > end]
        self.blocked = [r for r in self.rows if r["is_open"] and r["checkin"] and r["checkin"]["answer"] == "blocked"]
        self.new = [r for r in self.rows if start <= (r["task"].confirmed_at or "")[:10] <= end]

        self.people = {}
        for r in self.rows:
            p = self.people.setdefault(r["owner"], {"open": 0, "due_week": 0, "overdue": 0, "done": 0, "hours": 0})
            if r["is_open"]:
                p["open"] += 1
                p["hours"] += r["hours"]
                if r in self.left:
                    p["due_week"] += 1
                if r["days_late"]:
                    p["overdue"] += 1
            if r in self.done:
                p["done"] += 1
        for p in self.people.values():
            p["hours"] = round(p["hours"], 1)
            p["load"] = round(100 * p["hours"] / self.capacity) if self.capacity else 0

        due_this_week = [r for r in self.rows if r["due"] and start <= r["due"] <= end]
        finished = sum(1 for r in due_this_week if not r["is_open"])
        self.summary = {
            "left": len(self.left), "overdue": len(self.overdue), "done": len(self.done),
            "blocked": len(self.blocked), "new": len(self.new), "later": len(self.later),
            "no_date": len(self.no_date),
            "on_time_rate": round(100 * finished / len(due_this_week)) if due_this_week else None,
        }

    @staticmethod
    def _milestones(task_ids):
        if not task_ids:
            return {}
        marks = ",".join("?" * len(task_ids))
        result = {}
        for m in query(f"SELECT task_id, done_at FROM milestones WHERE task_id IN ({marks})", tuple(task_ids)):
            total, done = result.get(m["task_id"], (0, 0))
            result[m["task_id"]] = (total + 1, done + (1 if m["done_at"] else 0))
        return result

    @staticmethod
    def _latest_checkins():
        rows = query("""SELECT c.task_id, c.answer, c.note, c.answered_at FROM check_ins c
                        JOIN (SELECT task_id, MAX(answered_at) AS last FROM check_ins GROUP BY task_id) x
                          ON x.task_id = c.task_id AND x.last = c.answered_at""")
        return {r["task_id"]: {"answer": r["answer"], "label": CHECKIN_ANSWERS.get(r["answer"], r["answer"]),
                               "note": r["note"] or "", "when": r["answered_at"][:10]} for r in rows}

    @staticmethod
    def _progress(task, milestone_counts):
        if task.status == "done":
            return 100
        if milestone_counts and milestone_counts[0]:
            return round(100 * milestone_counts[1] / milestone_counts[0])
        return STATUS_PROGRESS.get(task.status, 0)

    @staticmethod
    def _milestone_text(milestone_counts):
        return f"{milestone_counts[1]}/{milestone_counts[0]}" if milestone_counts else ""

    @property
    def title(self):
        return f"Weekly progress {self.start:%d %b} to {self.end:%d %b %Y}"

    # ---------------- Excel ----------------
    def to_excel(self):
        book = Workbook()
        head_fill, head_font = PatternFill("solid", fgColor="464775"), Font(bold=True, color="FFFFFF")
        red = PatternFill("solid", fgColor="FBEBEB")

        def header(sheet, columns, widths):
            sheet.append(columns)
            for cell in sheet[sheet.max_row]:
                cell.fill, cell.font = head_fill, head_font
            for i, w in enumerate(widths):
                sheet.column_dimensions[chr(65 + i)].width = w
            sheet.freeze_panes = sheet.cell(row=sheet.max_row + 1, column=1)

        s = book.active
        s.title = "Summary"
        s.append([self.title])
        s["A1"].font = Font(bold=True, size=14)
        s.append([f"Made {datetime.now():%d %b %Y %H:%M} for {self.user.name}"])
        s.append([])
        for label, key in (("Left this week (incl. overdue)", "left"), ("Overdue", "overdue"),
                           ("Done this week", "done"), ("Blocked (last check-in)", "blocked"),
                           ("New tasks confirmed this week", "new"), ("Due after this week", "later"),
                           ("Open with no deadline", "no_date")):
            s.append([label, self.summary[key]])
        s.append(["Due this week and finished (%)",
                  self.summary["on_time_rate"] if self.summary["on_time_rate"] is not None else "-"])
        s.column_dimensions["A"].width, s.column_dimensions["B"].width = 34, 12

        s = book.create_sheet("Left this week")
        header(s, ["Due", "Days late", "Task", "Project", "Owner", "With now", "Status", "Progress %",
                   "Milestones", "Last check-in", "Check-in note"], [12, 10, 50, 12, 18, 18, 20, 11, 11, 24, 36])
        for r in self.left:
            s.append([r["due"], r["days_late"] or None, self._safe(r["action"]), r["engagement"], r["owner"],
                      r["holder"], r["status"], r["progress"], r["milestones"],
                      f'{r["checkin"]["label"]} ({r["checkin"]["when"]})' if r["checkin"] else "None yet",
                      self._safe(r["checkin"]["note"]) if r["checkin"] else ""])
            if r["days_late"]:
                for cell in s[s.max_row]:
                    cell.fill = red

        s = book.create_sheet("Done this week")
        header(s, ["Done on", "Task", "Project", "Owner", "Was due"], [12, 50, 12, 18, 12])
        for r in self.done:
            s.append([r["done_on"], self._safe(r["action"]), r["engagement"], r["owner"], r["due"]])

        s = book.create_sheet("By person")
        header(s, ["Owner", "Open", "Due this week", "Overdue", "Done this week", "Open hours", "Load %"],
               [22, 8, 14, 10, 14, 12, 9])
        for name, p in sorted(self.people.items()):
            s.append([name, p["open"], p["due_week"], p["overdue"], p["done"], p["hours"], p["load"]])

        for sheet in book.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    cell.alignment = Alignment(vertical="top", wrap_text=cell.column_letter in ("C", "K"))
        buffer = io.BytesIO()
        book.save(buffer)
        buffer.seek(0)
        return buffer

    @staticmethod
    def _safe(text):
        """Text starting with = + - @ would run as a formula in Excel."""
        return "'" + text if isinstance(text, str) and text[:1] in ("=", "+", "-", "@") else text

    # ---------------- PDF ----------------
    def to_pdf(self):
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                                topMargin=12 * mm, bottomMargin=12 * mm, title=self.title)
        styles = getSampleStyleSheet()
        small = styles["BodyText"].clone("small", fontSize=8, leading=10)
        purple = colors.HexColor("#464775")

        def cell(text):
            return Paragraph(str(text).replace("&", "&amp;").replace("<", "&lt;"), small)

        def table(data, widths, late_rows=()):
            t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
            style = [("BACKGROUND", (0, 0), (-1, 0), purple), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                     ("FONTSIZE", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                     ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc"))]
            style += [("BACKGROUND", (0, i), (-1, i), colors.HexColor("#FBEBEB")) for i in late_rows]
            t.setStyle(TableStyle(style))
            return t

        parts = [Paragraph(self.title, styles["Title"]),
                 Paragraph(f"For {self.user.name} · made {datetime.now():%d %b %Y %H:%M}", styles["Normal"]),
                 Spacer(1, 4 * mm)]
        rate = f'{self.summary["on_time_rate"]}%' if self.summary["on_time_rate"] is not None else "-"
        parts.append(table([["Left this week", "Overdue", "Done this week", "Blocked", "New this week",
                             "Due & finished"],
                            [self.summary["left"], self.summary["overdue"], self.summary["done"],
                             self.summary["blocked"], self.summary["new"], rate]], [42] * 6))
        parts += [Spacer(1, 5 * mm), Paragraph("Left this week (red = overdue)", styles["Heading3"])]
        data = [["Due", "Task", "Project", "Owner", "With now", "Status", "Progress", "Last check-in"]]
        late = []
        for i, r in enumerate(self.left, start=1):
            data.append([r["due"] + (f'\n{r["days_late"]}d late' if r["days_late"] else ""), cell(r["action"]),
                         r["engagement"], r["owner"], r["holder"], r["status"], f'{r["progress"]}%',
                         cell(f'{r["checkin"]["label"]} ({r["checkin"]["when"]}) {r["checkin"]["note"]}'
                              if r["checkin"] else "None yet")])
            if r["days_late"]:
                late.append(i)
        if len(data) == 1:
            data.append(["", "Nothing due this week", "", "", "", "", "", ""])
        parts.append(table(data, [20, 80, 20, 28, 28, 30, 16, 51], late))

        parts += [Spacer(1, 5 * mm), Paragraph("Done this week", styles["Heading3"])]
        data = [["Done on", "Task", "Project", "Owner", "Was due"]]
        data += [[r["done_on"], cell(r["action"]), r["engagement"], r["owner"], r["due"]] for r in self.done]
        if len(data) == 1:
            data.append(["", "Nothing finished yet this week", "", "", ""])
        parts.append(table(data, [22, 150, 25, 40, 25]))

        parts += [Spacer(1, 5 * mm), Paragraph("By person", styles["Heading3"])]
        data = [["Owner", "Open", "Due this week", "Overdue", "Done this week", "Open hours", "Load"]]
        data += [[n, p["open"], p["due_week"], p["overdue"], p["done"], p["hours"], f'{p["load"]}%']
                 for n, p in sorted(self.people.items())]
        parts.append(table(data, [50, 20, 30, 25, 30, 25, 20]))

        doc.build(parts)
        buffer.seek(0)
        return buffer
