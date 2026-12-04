"""MEMBER 4 - Engagements CRUD, team members, search, Excel export and import.

This module follows the same pattern as Member 1's Users page:
   route -> validate -> save -> flash message -> redirect.
"""
from datetime import date

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, url_for

from ..shared.db import query
from ..shared.security import login_required, manager_required
from ..shared.task_model import BOARD_STATUSES, Task
from .excel import ExcelExporter, ExcelImporter
from .models import SERVICE_LINES, Engagement

bp = Blueprint("engagements", __name__, url_prefix="/engagements", template_folder="templates")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _get_or_404(engagement_id):
    """Find the engagement, but only if this user is allowed to see it."""
    engagement = Engagement.get(engagement_id)
    visible_ids = {e["engagement_id"] for e in Engagement.list_for(g.user)}
    if engagement is None or engagement_id not in visible_ids:
        abort(404)
    return engagement


def _managers():
    return query("""SELECT user_id, name FROM users WHERE is_active = 1
                    AND role IN ('manager','associate_director','director') ORDER BY name""")


# ---------------- READ: list with search ----------------
@bp.route("/")
@login_required
def index():
    search = request.args.get("q", "").strip()
    return render_template("engagements/index.html", engagements=Engagement.list_for(g.user, search), search=search)


# ---------------- CREATE ----------------
@bp.route("/new", methods=["GET", "POST"])
@manager_required
def new():
    values = {"code": "", "client_name": "", "service_line": "assurance", "financial_year": "",
              "manager_id": g.user.user_id, "start_date": "", "end_date": "", "check_in_days": 2, "status": "active"}
    if request.method == "POST":
        values, errors = Engagement.validate(request.form)
        if not errors:
            engagement_id = Engagement.create(values)
            flash(f"Engagement {values['code']} created.", "success")
            return redirect(url_for("engagements.detail", engagement_id=engagement_id))
        for e in errors:
            flash(e, "error")
    return render_template("engagements/form.html", values=values, editing=None,
                           managers=_managers(), service_lines=SERVICE_LINES)


# ---------------- READ: one engagement ----------------
@bp.route("/<int:engagement_id>")
@login_required
def detail(engagement_id):
    engagement = _get_or_404(engagement_id)
    members = Engagement.members(engagement_id)
    member_ids = {m["user_id"] for m in members}
    candidates = [u for u in query("SELECT user_id, name FROM users WHERE is_active = 1 AND role != 'admin' ORDER BY name")
                  if u["user_id"] not in member_ids]
    tasks = Task.list_visible(g.user, statuses=BOARD_STATUSES, engagement_id=engagement_id)
    return render_template("engagements/detail.html", engagement=engagement, members=members,
                           candidates=candidates, tasks=tasks)


# ---------------- UPDATE ----------------
@bp.route("/<int:engagement_id>/edit", methods=["GET", "POST"])
@manager_required
def edit(engagement_id):
    engagement = _get_or_404(engagement_id)
    values = dict(engagement)
    if request.method == "POST":
        values, errors = Engagement.validate(request.form, editing_id=engagement_id)
        if not errors:
            Engagement.update(engagement_id, values)
            flash("Engagement updated.", "success")
            return redirect(url_for("engagements.detail", engagement_id=engagement_id))
        for e in errors:
            flash(e, "error")
    return render_template("engagements/form.html", values=values, editing=engagement,
                           managers=_managers(), service_lines=SERVICE_LINES)


# ---------------- DELETE ----------------
@bp.route("/<int:engagement_id>/delete", methods=["POST"])
@manager_required
def delete(engagement_id):
    engagement = _get_or_404(engagement_id)
    if Engagement.in_use(engagement_id):
        flash("This engagement has tasks or messages. Close it instead of deleting it.", "error")
        return redirect(url_for("engagements.detail", engagement_id=engagement_id))
    Engagement.delete(engagement_id)
    flash(f"Engagement {engagement['code']} deleted.", "success")
    return redirect(url_for("engagements.index"))


# ---------------- Team members ----------------
@bp.route("/<int:engagement_id>/members", methods=["POST"])
@manager_required
def member_add(engagement_id):
    _get_or_404(engagement_id)
    user_id = request.form.get("user_id", type=int)
    if not user_id or not query("SELECT 1 FROM users WHERE user_id = ? AND is_active = 1 AND role != 'admin'",
                                (user_id,), one=True):
        flash("Choose a person to add.", "error")
    else:
        Engagement.add_member(engagement_id, user_id)
        flash("Team member added. They can now see this engagement's tasks.", "success")
    return redirect(url_for("engagements.detail", engagement_id=engagement_id))


@bp.route("/<int:engagement_id>/members/<int:user_id>/remove", methods=["POST"])
@manager_required
def member_remove(engagement_id, user_id):
    engagement = _get_or_404(engagement_id)
    if user_id == engagement["manager_id"]:
        flash("The manager cannot be removed. Change the manager first.", "error")
    else:
        Engagement.remove_member(engagement_id, user_id)
        flash("Team member removed.", "success")
    return redirect(url_for("engagements.detail", engagement_id=engagement_id))


# ---------------- Excel ----------------
@bp.route("/export.xlsx")
@login_required
def export():
    """Task register for everything this user can see (or one engagement with ?engagement=ID)."""
    engagement_id = request.args.get("engagement", type=int)
    tasks = Task.list_visible(g.user, statuses=BOARD_STATUSES, engagement_id=engagement_id)
    workbook = ExcelExporter(tasks).build().to_bytes()
    return send_file(workbook, mimetype=XLSX, as_attachment=True,
                     download_name=f"task-register-{date.today().isoformat()}.xlsx")


@bp.route("/template.xlsx")
@manager_required
def template():
    return send_file(ExcelImporter.template(), mimetype=XLSX, as_attachment=True,
                     download_name="engagement-import-template.xlsx")


@bp.route("/import", methods=["POST"])
@manager_required
def import_excel():
    upload = request.files.get("file")
    if not upload or not upload.filename.lower().endswith(".xlsx"):
        flash("Choose an .xlsx file made from the template.", "error")
        return redirect(url_for("engagements.index"))
    importer = ExcelImporter().run(upload.read(2 * 1024 * 1024))
    if importer.created:
        flash(f"{importer.created} engagement(s) imported.", "success")
    for error in importer.errors[:15]:
        flash(error, "error")
    if not importer.created and not importer.errors:
        flash("The file had no rows to import.", "warning")
    return redirect(url_for("engagements.index"))
