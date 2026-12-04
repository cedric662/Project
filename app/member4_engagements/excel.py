"""MEMBER 4 - Excel export and import (openpyxl).

ExcelExporter: builds the task register workbook (Register / Overdue / By owner sheets).
ExcelImporter: reads an engagement list from the template and checks every row before saving.
"""
import io
from datetime import date

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from ..shared.db import query
from .models import Engagement

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
HEADER_FONT = Font(bold=True, color="FFFFFF")
RED_FILL = PatternFill("solid", fgColor="FBEBEB")


class ExcelExporter:
    REGISTER_COLUMNS = ["Task ID", "Engagement", "Client", "Task", "Owner", "With now", "Status",
                        "Deadline", "Effort (h)", "Priority score", "Requested by", "Source"]

    def __init__(self, tasks):
        self.tasks = tasks
        self.workbook = Workbook()

    def build(self):
        self._register_sheet()
        self._overdue_sheet()
        self._owner_sheet()
        return self

    def to_bytes(self):
        buffer = io.BytesIO()
        self.workbook.save(buffer)
        buffer.seek(0)
        return buffer

    @staticmethod
    def _safe(text):
        """Text starting with = + - @ would run as a formula in Excel. Put an apostrophe in front."""
        return "'" + text if isinstance(text, str) and text[:1] in ("=", "+", "-", "@") else text

    def _row(self, t):
        return [t.task_id, t.engagement_code, self._safe(t.client_name), self._safe(t.action), t.owner_name, t.holder_display,
                t.status_label, t.due_date, t.effort_hours, t.priority_score if t.is_open else None,
                self._safe(t.requested_by), f"Message #{t.source_id}" if t.source_id else "Added by hand"]

    def _write_header(self, sheet, columns, widths):
        sheet.append(columns)
        for cell in sheet[1]:
            cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        for index, width in enumerate(widths):
            sheet.column_dimensions[chr(65 + index)].width = width
        sheet.freeze_panes = "A2"

    def _register_sheet(self):
        sheet = self.workbook.active
        sheet.title = "Register"
        self._write_header(sheet, self.REGISTER_COLUMNS, [9, 12, 26, 50, 18, 18, 20, 12, 10, 13, 18, 16])
        for task in self.tasks:
            sheet.append(self._row(task))
            if task.is_overdue:
                for cell in sheet[sheet.max_row]:
                    cell.fill = RED_FILL

    def _overdue_sheet(self):
        sheet = self.workbook.create_sheet("Overdue")
        self._write_header(sheet, ["Days late"] + self.REGISTER_COLUMNS, [10, 9, 12, 26, 50, 18, 18, 20, 12, 10, 13, 18, 16])
        late = [t for t in self.tasks if t.is_overdue]
        late.sort(key=lambda t: t.due_date)
        for task in late:
            days = (date.today() - date.fromisoformat(task.due_date)).days
            sheet.append([days] + self._row(task))

    def _owner_sheet(self):
        sheet = self.workbook.create_sheet("By owner")
        self._write_header(sheet, ["Owner", "Open tasks", "Overdue", "Open hours"], [24, 12, 12, 12])
        totals = {}
        for task in self.tasks:
            if not task.is_open:
                continue
            row = totals.setdefault(task.owner_name or "Nobody", [0, 0, 0.0])
            row[0] += 1
            row[1] += 1 if task.is_overdue else 0
            row[2] += task.effort_hours or 0
        for owner, (open_count, overdue, hours) in sorted(totals.items()):
            sheet.append([owner, open_count, overdue, hours])


class ExcelImporter:
    COLUMNS = ["code", "client_name", "service_line", "financial_year", "manager_email",
               "start_date", "end_date", "check_in_days"]
    MAX_ROWS = 500

    def __init__(self):
        self.created = 0
        self.errors = []          # ["Row 3: Code must look like ENG-001", ...]

    @classmethod
    def template(cls):
        """An empty workbook with the right headers and one example row."""
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Engagements"
        sheet.append(cls.COLUMNS)
        for cell in sheet[1]:
            cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        sheet.append(["ENG-101", "Example Client Pte Ltd", "assurance", "FY2026", "mei.lim@cla.test",
                      "2026-11-01", "2027-02-28", 2])
        for index in range(len(cls.COLUMNS)):
            sheet.column_dimensions[chr(65 + index)].width = 22
        buffer = io.BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        return buffer

    def run(self, file_bytes):
        try:
            sheet = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True).active
        except Exception:
            self.errors.append("That file is not a valid .xlsx workbook.")
            return self
        rows = list(sheet.iter_rows(values_only=True))
        if not rows or [str(c or "").strip().lower() for c in rows[0][:len(self.COLUMNS)]] != self.COLUMNS:
            self.errors.append("The header row does not match the template. Download the template and try again.")
            return self
        if len(rows) - 1 > self.MAX_ROWS:
            self.errors.append(f"Too many rows (limit {self.MAX_ROWS}).")
            return self
        for number, row in enumerate(rows[1:], start=2):
            if not any(row):
                continue                                   # skip blank lines
            data = dict(zip(self.COLUMNS, list(row) + [None] * len(self.COLUMNS)))
            data["manager_id"] = self._manager_id(data.pop("manager_email"))
            values, row_errors = Engagement.validate(data)       # same rules as the web form
            if row_errors:
                self.errors.append(f"Row {number}: " + " ".join(row_errors))
            else:
                Engagement.create(values)
                self.created += 1
        return self

    @staticmethod
    def _manager_id(email):
        row = query("SELECT user_id FROM users WHERE lower(email) = lower(?)", (str(email or "").strip(),), one=True)
        return row["user_id"] if row else None
