"""MEMBER 3 - Board, dashboard, Today's focus, priority re-rank, milestones, check-ins, notifications.

CRUD #1: milestones   CRUD #2: check-ins
"""
from datetime import date, datetime, timedelta

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

from ..shared.db import execute, now_str, query
from ..shared.notify import notify
from ..shared.security import login_required, manager_required
from ..shared.task_model import BOARD_STATUSES, OPEN_STATUSES, STATUS_LABELS, Task, TaskRuleError
from ..shared.microsoft import GraphError
from .calendar import sync_task_event, upcoming_meetings
from .reminders import run_due_reminders
from .weekly import WeeklyReport
from .services import (BoardColumn, CHECKIN_ANSWERS, CheckIn, Milestone, group_tasks, manager_conflicts, workload)

bp = Blueprint("board", __name__, url_prefix="/board", template_folder="templates")


def _get_task_or_404(task_id, need_edit=False):
    task = Task.get(task_id)
    if task is None or not task.can_be_seen_by(g.user):
        abort(404)
    if need_edit and not task.can_be_edited_by(g.user):
        abort(403)
    return task


def _engagement_choices(tasks):
    return sorted({(t.engagement_id, t.engagement_code) for t in tasks if t.engagement_id}, key=lambda e: e[1])


# ---------------- Kanban board ----------------
@bp.route("/")
@login_required
def board():
    engagement_id = request.args.get("engagement", type=int)
    mine = request.args.get("mine") == "1"
    all_tasks = Task.list_visible(g.user, statuses=BOARD_STATUSES)
    tasks = [t for t in all_tasks
             if (not engagement_id or t.engagement_id == engagement_id)
             and (not mine or g.user.user_id in (t.owner_id, t.holder_id))]
    recent = (datetime.now() - timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S")
    custom = BoardColumn.all()
    custom_ids = {c["column_id"] for c in custom}

    # Build the lists left to right: each built-in status, followed by the custom lists under it.
    lists = []
    for status in BOARD_STATUSES:
        lists.append({"status": status, "column_id": None, "name": STATUS_LABELS[status], "tasks": []})
        for c in custom:
            if c["base_status"] == status:
                lists.append({"status": status, "column_id": c["column_id"], "name": c["name"], "tasks": [],
                              "row": c})
    by_key = {(item["status"], item["column_id"]): item for item in lists}
    for task in tasks:
        if task.status == "done" and (task.completed_at or "") < recent:
            continue                                    # old finished work drops off the board
        column_id = task.column_id if task.column_id in custom_ids else None
        by_key[(task.status, column_id)]["tasks"].append(task)
    for item in lists:
        item["tasks"].sort(key=lambda t: t.priority_score, reverse=True)
    return render_template("board/board.html", lists=lists, engagements=_engagement_choices(all_tasks),
                           engagement_id=engagement_id, mine=mine, board_statuses=BOARD_STATUSES)


def _move(task, form_or_json):
    try:
        column_id = int(form_or_json.get("column_id")) if form_or_json.get("column_id") not in (None, "") else None
    except (TypeError, ValueError):
        raise TaskRuleError("Unknown list.")
    task.move_to(g.user, form_or_json.get("status", ""), review_link=form_or_json.get("review_link"),
                 column_id=column_id)


@bp.route("/tasks/<int:task_id>/status", methods=["PATCH"])
@login_required
def task_status_api(task_id):
    """Called by kanban.js when a card is dropped on a column. Talks JSON, not HTML."""
    task = Task.get(task_id)
    if task is None or not task.can_be_seen_by(g.user):
        return jsonify(error="not_found", message="Task not found."), 404
    if not task.can_be_edited_by(g.user):
        return jsonify(error="forbidden", message="You cannot move this task."), 403
    data = request.get_json(silent=True) or {}
    try:
        _move(task, data)
    except TaskRuleError as error:
        return jsonify(error="rule", message=str(error)), 422
    return jsonify(task_id=task.task_id, status=task.status, status_label=STATUS_LABELS[task.status])


@bp.route("/tasks/<int:task_id>/status", methods=["POST"])
@login_required
def task_status_form(task_id):
    """Same move, from the form on the task page."""
    task = _get_task_or_404(task_id, need_edit=True)
    try:
        _move(task, request.form)
        flash(f"Moved to {task.status_label}.", "success")
    except TaskRuleError as error:
        flash(str(error), "error")
    return redirect(url_for("review.task_detail", task_id=task_id))


# ---------------- Dashboard (team view) ----------------
@bp.route("/dashboard")
@login_required
def dashboard():
    if g.user.is_admin():
        return redirect(url_for("auth.users"))
    group_by = request.args.get("group") or session.get("group_by", "engagement")
    if group_by not in ("engagement", "person", "deadline"):
        group_by = "engagement"
    session["group_by"] = group_by                       # remembered per user
    line = request.args.get("line", "")

    tasks = Task.list_visible(g.user, statuses=OPEN_STATUSES)
    lines = sorted({t.service_line for t in tasks if t.service_line})
    if line:
        tasks = [t for t in tasks if t.service_line == line]

    today = date.today().isoformat()
    week = (date.today() + timedelta(days=7)).isoformat()
    last = CheckIn.last_by_task()
    default_days = current_app.config["CHECK_IN_DAYS"]
    names = {r["user_id"]: r["name"] for r in query("SELECT user_id, name FROM users")}
    stats = {
        "open": len(tasks),
        "due_week": sum(1 for t in tasks if t.due_date and today <= t.due_date <= week),
        "overdue": sum(1 for t in tasks if t.is_overdue),
        "with_client": sum(1 for t in tasks if t.status == "with_client"),
        "to_review": len(Task.list_visible(g.user, statuses=["suggested"])) if g.user.can_review() else None,
    }
    return render_template(
        "board/dashboard.html", stats=stats, groups=group_tasks(tasks, group_by), group_by=group_by,
        lines=lines, line=line,
        workload=workload(tasks, current_app.config["WEEKLY_CAPACITY_HOURS"]),
        conflicts=manager_conflicts(tasks, names),
        waiting_on_me=[t for t in tasks if t.holder_id == g.user.user_id and t.owner_id != g.user.user_id],
        missed=[t for t in tasks if t.owner_id != g.user.user_id and CheckIn.is_due(t, last, default_days)]
        if g.user.can_review() else [],
        behind=Milestone.behind_schedule())


# ---------------- Weekly progress report (managers) ----------------
def _weekly_report():
    try:
        day = date.fromisoformat(request.args.get("week", ""))
    except ValueError:
        day = date.today()
    return WeeklyReport(g.user, day, current_app.config["WEEKLY_CAPACITY_HOURS"])


@bp.route("/weekly")
@manager_required
def weekly():
    report = _weekly_report()
    return render_template("board/weekly.html", report=report,
                           prev_week=(report.start - timedelta(days=7)).isoformat(),
                           next_week=(report.start + timedelta(days=7)).isoformat())


@bp.route("/weekly.xlsx")
@manager_required
def weekly_excel():
    report = _weekly_report()
    return send_file(report.to_excel(), as_attachment=True, download_name=f"weekly-progress-{report.start}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/weekly.pdf")
@manager_required
def weekly_pdf():
    report = _weekly_report()
    return send_file(report.to_pdf(), as_attachment=True, download_name=f"weekly-progress-{report.start}.pdf",
                     mimetype="application/pdf")


# ---------------- Today's focus ----------------
@bp.route("/focus")
@login_required
def focus():
    tasks = [t for t in Task.list_visible(g.user, statuses=OPEN_STATUSES)
             if g.user.user_id in (t.owner_id, t.holder_id)]
    rows = sorted(((t, t.priority_breakdown()) for t in tasks), key=lambda pair: pair[1]["score"], reverse=True)
    overrides = query("""SELECT p.*, u.name AS who, t.action FROM priority_overrides p
                         JOIN users u ON u.user_id = p.user_id JOIN tasks t ON t.task_id = p.task_id
                         WHERE t.owner_id = ? ORDER BY p.override_id DESC LIMIT 5""", (g.user.user_id,))
    return render_template("board/focus.html", rows=rows, overrides=overrides)


@bp.route("/tasks/<int:task_id>/rank", methods=["POST"])
@manager_required
def task_rank(task_id):
    """A manager moves a task up or down. CLA: any change must have 'a basis', so a reason is required."""
    task = _get_task_or_404(task_id)
    rank = request.form.get("rank", type=int) or None
    reason = request.form.get("reason", "").strip()
    if rank is not None and not 1 <= rank <= 5:
        flash("Rank must be 1 to 5.", "error")
    elif not 5 <= len(reason) <= 200:
        flash("Give a reason for changing the priority (5 to 200 characters).", "error")
    else:
        execute("INSERT INTO priority_overrides (task_id, user_id, old_rank, new_rank, reason) VALUES (?,?,?,?,?)",
                (task_id, g.user.user_id, task.manager_rank, rank, reason))
        task.update(g.user.user_id, manager_rank=rank)
        if task.owner_id and task.owner_id != g.user.user_id:
            notify(task.owner_id, f"{g.user.name} set '{task.action[:40]}' to rank {rank or 'none'}: {reason}",
                   url_for("board.focus"))
        flash("Priority updated.", "success")
    return redirect(url_for("review.task_detail", task_id=task_id))


@bp.route("/tasks/<int:task_id>/chased", methods=["POST"])
@manager_required
def task_chased(task_id):
    task = _get_task_or_404(task_id)
    task.update(g.user.user_id, last_chased_at=now_str())
    if task.owner_id and task.owner_id != g.user.user_id:
        notify(task.owner_id, f"Chased: {task.action[:50]} (priority raised)", url_for("board.focus"))
    flash("Marked as chased. Its priority is raised for 24 hours.", "success")
    return redirect(url_for("review.task_detail", task_id=task_id))


# ---------------- Milestones CRUD ----------------
@bp.route("/tasks/<int:task_id>/milestones", methods=["POST"])
@login_required
def milestone_add(task_id):                                         # CREATE
    task = _get_task_or_404(task_id, need_edit=True)
    title, due, error = Milestone.validate(request.form)
    if not error and task.due_date and due > task.due_date:
        error = "A milestone cannot be after the task deadline."
    if error:
        flash(error, "error")
    else:
        Milestone.add(task_id, title, due)
    return redirect(url_for("review.task_detail", task_id=task_id))


def _milestone_and_task(milestone_id):
    milestone = Milestone.get(milestone_id)
    if milestone is None:
        abort(404)
    return milestone, _get_task_or_404(milestone["task_id"], need_edit=True)


@bp.route("/milestones/<int:milestone_id>/edit", methods=["POST"])
@login_required
def milestone_edit(milestone_id):                                   # UPDATE
    milestone, task = _milestone_and_task(milestone_id)
    title, due, error = Milestone.validate(request.form)
    if error:
        flash(error, "error")
    else:
        Milestone.edit(milestone_id, title, due)
    return redirect(url_for("review.task_detail", task_id=task.task_id))


@bp.route("/milestones/<int:milestone_id>/toggle", methods=["POST"])
@login_required
def milestone_toggle(milestone_id):                                 # UPDATE (done / not done)
    milestone, task = _milestone_and_task(milestone_id)
    Milestone.toggle(milestone)
    return redirect(url_for("review.task_detail", task_id=task.task_id))


@bp.route("/milestones/<int:milestone_id>/delete", methods=["POST"])
@login_required
def milestone_delete(milestone_id):                                 # DELETE
    milestone, task = _milestone_and_task(milestone_id)
    Milestone.delete(milestone_id)
    return redirect(url_for("review.task_detail", task_id=task.task_id))


# ---------------- Check-ins CRUD ----------------
@bp.route("/checkins")
@login_required
def checkins():                                                     # READ
    last = CheckIn.last_by_task()
    days = current_app.config["CHECK_IN_DAYS"]
    mine = Task.list_visible(g.user, statuses=OPEN_STATUSES, owner_id=g.user.user_id)
    due = [t for t in mine if CheckIn.is_due(t, last, days)]
    return render_template("board/checkins.html", due=due, history=CheckIn.mine(g.user.user_id),
                           answers=CHECKIN_ANSWERS)


@bp.route("/checkins/<int:task_id>", methods=["POST"])
@login_required
def checkin_answer(task_id):                                        # CREATE
    task = _get_task_or_404(task_id)
    if task.owner_id != g.user.user_id:
        abort(403)
    answer = request.form.get("answer", "")
    note = request.form.get("note", "").strip()[:300]
    if answer not in CHECKIN_ANSWERS:
        flash("Choose an answer.", "error")
        return redirect(url_for("board.checkins"))
    # One click also moves the task, so the board updates without a manager asking.
    new_status = {"on_track": "in_progress" if task.status in ("todo", "pending_clarification") else task.status,
                  "blocked": "pending_clarification", "with_client": "with_client",
                  "ready_for_review": "with_reviewer"}[answer]
    try:
        task.move_to(g.user, new_status, review_link=request.form.get("review_link"))
    except TaskRuleError as error:
        flash(str(error), "error")
        return redirect(url_for("board.checkins"))
    CheckIn.add(task_id, g.user.user_id, answer, note)
    if answer == "blocked":
        manager_id = task.engagement_manager_id or task.confirmed_by
        if manager_id and manager_id != g.user.user_id:
            notify(manager_id, f"{g.user.name} is blocked on: {task.action[:50]}. {note}",
                   url_for("review.task_detail", task_id=task_id))
    flash("Check-in saved. The board is updated.", "success")
    return redirect(url_for("board.checkins"))


def _own_checkin_or_403(checkin_id):
    checkin = CheckIn.get(checkin_id)
    if checkin is None:
        abort(404)
    if checkin["user_id"] != g.user.user_id:
        abort(403)
    return checkin


@bp.route("/checkins/<int:checkin_id>/edit", methods=["POST"])
@login_required
def checkin_edit(checkin_id):                                       # UPDATE (the note)
    _own_checkin_or_403(checkin_id)
    execute("UPDATE check_ins SET note = ? WHERE checkin_id = ?",
            (request.form.get("note", "").strip()[:300], checkin_id))
    flash("Note updated.", "success")
    return redirect(url_for("board.checkins"))


@bp.route("/checkins/<int:checkin_id>/delete", methods=["POST"])
@login_required
def checkin_delete(checkin_id):                                     # DELETE
    _own_checkin_or_403(checkin_id)
    execute("DELETE FROM check_ins WHERE checkin_id = ?", (checkin_id,))
    flash("Check-in removed.", "success")
    return redirect(url_for("board.checkins"))


# ---------------- Notifications (pop-ups) ----------------
@bp.route("/notifications")
@login_required
def notifications():
    rows = query("SELECT * FROM notifications WHERE user_id = ? ORDER BY notification_id DESC LIMIT 100",
                 (g.user.user_id,))
    return render_template("board/notifications.html", notifications=rows)


@bp.route("/notifications/unread.json")
@login_required
def notifications_unread():
    if not g.user.is_admin():
        run_due_reminders(g.user)              # creates today's due / overdue / check-in reminders once
    rows = query("""SELECT notification_id, message, link FROM notifications
                    WHERE user_id = ? AND is_read = 0 ORDER BY notification_id DESC LIMIT 10""", (g.user.user_id,))
    total = query("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND is_read = 0",
                  (g.user.user_id,), one=True)["n"]
    return jsonify(count=total, items=[{"id": r["notification_id"], "message": r["message"], "link": r["link"]}
                                       for r in rows])


@bp.route("/notifications/read-all", methods=["POST"])
@login_required
def notifications_read_all():
    execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (g.user.user_id,))
    return redirect(url_for("board.notifications"))


# ---------------- Outlook Calendar ----------------
@bp.route("/meetings/soon.json")
@login_required
def meetings_soon():
    """Polled by notifications.js: meetings in the user's Outlook Calendar starting within 15 minutes."""
    from .meetings import meetings_starting_soon
    limit = current_app.config["MEETING_ALERT_MINUTES"]
    rooms = meetings_starting_soon(g.user, limit)
    for room in rooms:
        room["link"] = url_for("meetings.room", meeting_id=room["meeting_id"])
    return jsonify(items=rooms + upcoming_meetings(g.user.user_id))


@bp.route("/tasks/<int:task_id>/calendar", methods=["POST"])
@login_required
def task_calendar(task_id):
    """Button on the task page: put (or refresh) this task's deadline in the owner's Outlook Calendar."""
    task = _get_task_or_404(task_id, need_edit=True)
    if not task.due_date or not task.is_open:
        flash("Only open tasks with a deadline go in the calendar.", "error")
    else:
        try:
            sync_task_event(task, raise_errors=True)
            flash("The deadline is in the owner's Outlook Calendar with a 15-minute reminder.", "success")
        except GraphError as problem:
            flash(str(problem), "error")
    return redirect(url_for("review.task_detail", task_id=task_id))


# ---------------- Custom board lists CRUD (managers) ----------------
@bp.route("/columns", methods=["POST"])
@manager_required
def column_add():                                                   # CREATE
    name, base_status, error = BoardColumn.validate(request.form)
    if error:
        flash(error, "error")
    else:
        BoardColumn.add(name, base_status, g.user.user_id)
        flash(f'List "{name}" added after {STATUS_LABELS[base_status]}.', "success")
    return redirect(url_for("board.board"))


def _column_or_404(column_id):
    column = BoardColumn.get(column_id)
    if column is None:
        abort(404)
    return column


@bp.route("/columns/<int:column_id>/edit", methods=["POST"])
@manager_required
def column_edit(column_id):                                         # UPDATE (rename / move to another status)
    column = _column_or_404(column_id)
    name, base_status, error = BoardColumn.validate(request.form, editing_id=column_id)
    if error:
        flash(error, "error")
    else:
        BoardColumn.edit(column, name, base_status, g.user.user_id)
        flash("List updated.", "success")
    return redirect(url_for("board.board"))


@bp.route("/columns/<int:column_id>/move/<direction>", methods=["POST"])
@manager_required
def column_move(column_id, direction):                              # UPDATE (order)
    if direction not in ("left", "right"):
        abort(404)
    BoardColumn.move(_column_or_404(column_id), direction)
    return redirect(url_for("board.board"))


@bp.route("/columns/<int:column_id>/delete", methods=["POST"])
@manager_required
def column_delete(column_id):                                       # DELETE
    column = _column_or_404(column_id)
    BoardColumn.delete(column_id)
    flash(f'List "{column["name"]}" deleted. Its cards moved back to {STATUS_LABELS[column["base_status"]]}.',
          "success")
    return redirect(url_for("board.board"))


# ---------------- Ask for an update now ----------------
@bp.route("/tasks/<int:task_id>/request-checkin", methods=["POST"])
@manager_required
def task_request_checkin(task_id):
    """A manager asks the owner for an update straight away (also handy for testing check-ins)."""
    task = _get_task_or_404(task_id)
    if not task.owner_id or task.status not in ("todo", "in_progress", "pending_clarification"):
        flash("Updates can only be requested for open tasks that are with their owner.", "error")
    else:
        task.update(g.user.user_id, checkin_requested_at=now_str())
        if task.owner_id != g.user.user_id:
            notify(task.owner_id, f"{g.user.name} asked for an update: {task.action[:50]}", url_for("board.checkins"))
        flash("Update requested. It now shows on the owner's Check-ins page.", "success")
    return redirect(url_for("review.task_detail", task_id=task_id))

