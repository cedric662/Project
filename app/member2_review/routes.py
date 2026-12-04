"""MEMBER 2 - Review queue (the 'ATS' step), task page, comments and handovers.

AI suggestions are treated like job applicants: they wait in a queue and a manager
confirms, edits or dismisses each one. Nothing reaches the board without a person.
"""
from datetime import date

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from ..shared.db import execute, now_str, query
from ..shared.notify import notify
from ..shared.security import login_required, manager_required
from ..shared.task_model import BOARD_STATUSES, Task, TaskRuleError
from .models import Comment, Handover

bp = Blueprint("review", __name__, url_prefix="/review", template_folder="templates")

DISMISS_REASONS = ["Not a task", "FYI only", "Duplicate", "Already done", "Other"]


# ---------------- helpers ----------------
def _get_task_or_404(task_id):
    task = Task.get(task_id)
    if task is None or not task.can_be_seen_by(g.user):
        abort(404)
    return task


def _people():
    return query("SELECT user_id, name, role FROM users WHERE is_active = 1 AND role != 'admin' ORDER BY name")


def _engagements():
    return query("SELECT engagement_id, code, client_name FROM engagements WHERE status = 'active' ORDER BY code")


def _validate_task_form(form):
    """Shared by confirm, edit and new. Returns (values, errors)."""
    errors = []
    action = form.get("action", "").strip()
    if not 5 <= len(action) <= 200:
        errors.append("Describe the task in 5 to 200 characters.")

    owner_id = form.get("owner_id", type=int)
    if not owner_id or not query("SELECT 1 FROM users WHERE user_id = ? AND is_active = 1 AND role != 'admin'",
                                 (owner_id,), one=True):
        errors.append("Choose an owner.")

    engagement_id = form.get("engagement_id", type=int) or None
    if engagement_id and not query("SELECT 1 FROM engagements WHERE engagement_id = ?", (engagement_id,), one=True):
        errors.append("Unknown engagement.")

    due_date = form.get("due_date", "").strip() or None
    if due_date:
        try:
            date.fromisoformat(due_date)
        except ValueError:
            errors.append("Deadline must be a real date.")

    try:
        effort = float(form.get("effort_hours", "2"))
        if not 0.25 <= effort <= 200:
            raise ValueError
    except ValueError:
        effort = 2.0
        errors.append("Effort must be between 0.25 and 200 hours.")

    rank = form.get("manager_rank", type=int) or None
    if rank is not None and not 1 <= rank <= 5:
        errors.append("Rank must be 1 to 5.")
    return {"action": action, "owner_id": owner_id, "engagement_id": engagement_id, "due_date": due_date,
            "effort_hours": effort, "manager_rank": rank}, errors


def _remaining_flags(task, values):
    """Flags are removed once a person has filled in the missing detail."""
    flags = set(task.flag_list) - {"low_confidence", "vague_action"}
    if values["owner_id"]:
        flags.discard("no_owner")
    if values["due_date"]:
        flags.discard("no_due_date")
    return ",".join(sorted(flags))


# ---------------- Review queue ----------------
@bp.route("/")
@manager_required
def queue():
    only_flagged = request.args.get("flagged") == "1"
    tasks = Task.list_visible(g.user, statuses=["suggested"])
    if only_flagged:
        tasks = [t for t in tasks if t.flag_list]
    tasks.sort(key=lambda t: t.confidence or 0, reverse=True)
    visible_ids = {t.task_id for t in Task.list_visible(g.user)}
    suggestions = [s for s in _pending_suggestions() if s["task_id"] in visible_ids]
    return render_template("review/queue.html", tasks=tasks, suggestions=suggestions,
                           only_flagged=only_flagged, dismiss_reasons=DISMISS_REASONS)


def _pending_suggestions(task_id=None):
    sql = """SELECT s.*, t.action AS task_action, t.due_date AS current_due, t.status AS current_status,
                    m.subject AS source_subject
             FROM task_suggestions s JOIN tasks t ON t.task_id = s.task_id
             LEFT JOIN message_sources m ON m.source_id = s.source_id
             WHERE s.status = 'pending'"""
    if task_id:
        return query(sql + " AND s.task_id = ? ORDER BY s.suggestion_id", (task_id,))
    return query(sql + " ORDER BY s.suggestion_id")


@bp.route("/<int:task_id>/confirm", methods=["GET", "POST"])
@manager_required
def confirm(task_id):
    task = _get_task_or_404(task_id)
    if task.status != "suggested":
        flash("That task was already reviewed.", "warning")
        return redirect(url_for("review.queue"))
    values = {"action": task.action, "owner_id": task.owner_id, "engagement_id": task.engagement_id,
              "due_date": task.due_date, "effort_hours": task.effort_hours, "manager_rank": task.manager_rank}
    if request.method == "POST":
        values, errors = _validate_task_form(request.form)
        if not errors:
            task.update(g.user.user_id, **values, holder_id=values["owner_id"], status="todo",
                        confirmed_by=g.user.user_id, confirmed_at=now_str(), flags=_remaining_flags(task, values))
            if values["owner_id"] != g.user.user_id:
                notify(values["owner_id"], f"New task from {g.user.name}: {values['action'][:60]}",
                       url_for("review.task_detail", task_id=task_id))
            flash("Task confirmed and added to the board.", "success")
            return redirect(url_for("review.queue"))
        for e in errors:
            flash(e, "error")
    source = query("SELECT * FROM message_sources WHERE source_id = ?", (task.source_id,), one=True)
    return render_template("review/confirm.html", task=task, values=values, source=source,
                           people=_people(), engagements=_engagements())


@bp.route("/<int:task_id>/dismiss", methods=["POST"])
@manager_required
def dismiss(task_id):
    task = _get_task_or_404(task_id)
    reason = request.form.get("reason", "")
    if task.status != "suggested":
        flash("Only suggested tasks can be dismissed.", "error")
    elif reason not in DISMISS_REASONS:
        flash("Choose a reason for dismissing.", "error")
    else:
        task.update(g.user.user_id, status="dismissed", dismiss_reason=reason)
        flash("Suggestion dismissed.", "success")
    return redirect(url_for("review.queue"))


@bp.route("/bulk-confirm", methods=["POST"])
@manager_required
def bulk_confirm():
    """One click for the easy ones: only tasks with an owner and NO flags qualify."""
    confirmed = skipped = 0
    for task_id in request.form.getlist("task_ids", type=int):
        task = Task.get(task_id)
        if task and task.can_be_seen_by(g.user) and task.status == "suggested" and task.owner_id and not task.flag_list:
            task.update(g.user.user_id, status="todo", holder_id=task.owner_id,
                        confirmed_by=g.user.user_id, confirmed_at=now_str())
            notify(task.owner_id, f"New task from {g.user.name}: {task.action[:60]}",
                   url_for("review.task_detail", task_id=task_id))
            confirmed += 1
        else:
            skipped += 1
    flash(f"{confirmed} confirmed. {skipped} skipped (flagged tasks must be reviewed one by one).",
          "success" if confirmed else "warning")
    return redirect(url_for("review.queue"))


# ---------------- Suggested updates from follow-up emails ----------------
@bp.route("/suggestions/<int:suggestion_id>/<decision>", methods=["POST"])
@login_required
def decide_suggestion(suggestion_id, decision):
    s = query("SELECT * FROM task_suggestions WHERE suggestion_id = ? AND status = 'pending'",
              (suggestion_id,), one=True)
    if s is None or decision not in ("accept", "dismiss"):
        abort(404)
    task = _get_task_or_404(s["task_id"])
    if not task.can_be_edited_by(g.user):
        abort(403)
    if decision == "accept":
        try:
            if s["field"] == "due_date":
                task.update(g.user.user_id, due_date=s["new_value"])
            elif s["field"] == "chased":
                task.update(g.user.user_id, last_chased_at=now_str())
            elif s["field"] == "status":
                task.move_to(g.user, s["new_value"], review_link=f"/capture/{s['source_id']}")
        except TaskRuleError as error:
            flash(str(error), "error")
            return redirect(request.referrer or url_for("review.task_detail", task_id=task.task_id))
    execute("UPDATE task_suggestions SET status = ?, decided_by = ? WHERE suggestion_id = ?",
            ("accepted" if decision == "accept" else "dismissed", g.user.user_id, suggestion_id))
    flash("Update applied." if decision == "accept" else "Update dismissed.", "success")
    return redirect(request.referrer or url_for("review.task_detail", task_id=task.task_id))


# ---------------- Task page ----------------
@bp.route("/task/<int:task_id>")
@login_required
def task_detail(task_id):
    task = _get_task_or_404(task_id)
    history = query("""SELECT h.*, u.name AS who FROM task_history h LEFT JOIN users u ON u.user_id = h.user_id
                       WHERE h.task_id = ? ORDER BY h.history_id DESC""", (task_id,))
    milestones = query("SELECT * FROM milestones WHERE task_id = ? ORDER BY due_date", (task_id,))
    names = {p["user_id"]: p["name"] for p in query("SELECT user_id, name FROM users")}
    return render_template("review/task_detail.html", task=task, history=history, milestones=milestones,
                           comments=Comment.for_task(task_id), handovers=Handover.for_task(task_id),
                           suggestions=_pending_suggestions(task_id), people=_people(), names=names,
                           board_statuses=BOARD_STATUSES, breakdown=task.priority_breakdown(),
                           today=date.today().isoformat())


@bp.route("/task/new", methods=["GET", "POST"])
@login_required
def task_new():
    """Anyone can give a task to anyone - including upwards to their manager (CLA asked for this)."""
    if g.user.is_admin():
        abort(403)
    values = {"action": "", "owner_id": g.user.user_id, "engagement_id": None, "due_date": "",
              "effort_hours": 2, "manager_rank": None}
    if request.method == "POST":
        values, errors = _validate_task_form(request.form)
        if not errors:
            if not g.user.can_review():
                values["manager_rank"] = None            # only managers rank
            task_id = Task.create(**values, holder_id=values["owner_id"], status="todo",
                                  requested_by=g.user.name, confidence=1.0, created_by=g.user.user_id,
                                  confirmed_by=g.user.user_id, confirmed_at=now_str())
            if values["owner_id"] != g.user.user_id:
                notify(values["owner_id"], f"{g.user.name} asked you: {values['action'][:60]}",
                       url_for("review.task_detail", task_id=task_id))
            flash("Task created.", "success")
            return redirect(url_for("review.task_detail", task_id=task_id))
        for e in errors:
            flash(e, "error")
    return render_template("review/task_form.html", values=values, task=None,
                           people=_people(), engagements=_engagements())


@bp.route("/task/<int:task_id>/edit", methods=["GET", "POST"])
@login_required
def task_edit(task_id):
    task = _get_task_or_404(task_id)
    if not task.can_be_edited_by(g.user):
        abort(403)
    values = {"action": task.action, "owner_id": task.owner_id, "engagement_id": task.engagement_id,
              "due_date": task.due_date, "effort_hours": task.effort_hours, "manager_rank": task.manager_rank}
    if request.method == "POST":
        values, errors = _validate_task_form(request.form)
        if not g.user.can_review():
            # Staff cannot reassign or re-rank by editing: ownership moves through a handover.
            values["owner_id"], values["manager_rank"] = task.owner_id, task.manager_rank
        if not errors:
            task.update(g.user.user_id, **values, flags=_remaining_flags(task, values))
            flash("Task updated.", "success")
            return redirect(url_for("review.task_detail", task_id=task_id))
        for e in errors:
            flash(e, "error")
    return render_template("review/task_form.html", values=values, task=task,
                           people=_people(), engagements=_engagements())


# ---------------- Comments CRUD (task chat) ----------------
@bp.route("/task/<int:task_id>/comments", methods=["POST"])
@login_required
def comment_add(task_id):                                           # CREATE
    task = _get_task_or_404(task_id)
    body, error = Comment.validate(request.form.get("body"))
    if error:
        flash(error, "error")
    else:
        Comment.add(task, g.user, body)
    return redirect(url_for("review.task_detail", task_id=task_id) + "#comments")


def _own_comment_or_403(comment_id):
    comment = Comment.get(comment_id)
    if comment is None:
        abort(404)
    _get_task_or_404(comment["task_id"])
    if comment["user_id"] != g.user.user_id:
        abort(403)                                                  # you can only change your own comments
    return comment


@bp.route("/comments/<int:comment_id>/edit", methods=["POST"])
@login_required
def comment_edit(comment_id):                                       # UPDATE
    comment = _own_comment_or_403(comment_id)
    body, error = Comment.validate(request.form.get("body"))
    if error:
        flash(error, "error")
    else:
        Comment.edit(comment_id, body)
    return redirect(url_for("review.task_detail", task_id=comment["task_id"]) + "#comments")


@bp.route("/comments/<int:comment_id>/delete", methods=["POST"])
@login_required
def comment_delete(comment_id):                                     # DELETE
    comment = _own_comment_or_403(comment_id)
    Comment.delete(comment_id)
    return redirect(url_for("review.task_detail", task_id=comment["task_id"]) + "#comments")


# ---------------- Handovers CRUD (ownership transfer) ----------------
@bp.route("/handovers")
@login_required
def handovers():                                                    # READ
    return render_template("review/handovers.html", handovers=Handover.for_user(g.user.user_id))


@bp.route("/task/<int:task_id>/handover", methods=["POST"])
@login_required
def handover_request(task_id):                                      # CREATE
    task = _get_task_or_404(task_id)
    to_user_id = request.form.get("to_user_id", type=int)
    reason = request.form.get("reason", "").strip()
    target = url_for("review.task_detail", task_id=task_id) + "#handover"
    if not (g.user.user_id == task.owner_id or g.user.can_review()):
        abort(403)
    if not task.is_open:
        flash("Only open tasks can be handed over.", "error")
    elif not to_user_id or to_user_id == task.owner_id or not query(
            "SELECT 1 FROM users WHERE user_id = ? AND is_active = 1 AND role != 'admin'", (to_user_id,), one=True):
        flash("Choose a different person to hand over to.", "error")
    elif not 5 <= len(reason) <= 300:
        flash("Give a reason (5 to 300 characters).", "error")
    elif query("SELECT 1 FROM handovers WHERE task_id = ? AND status = 'pending'", (task_id,), one=True):
        flash("There is already a pending handover for this task.", "error")
    else:
        Handover.request(task, g.user, to_user_id, reason)
        flash("Handover requested. The new owner has to accept it.", "success")
    return redirect(target)


@bp.route("/handovers/<int:handover_id>/<decision>", methods=["POST"])
@login_required
def handover_decide(handover_id, decision):                         # UPDATE (accept/reject) + DELETE (cancel)
    h = Handover.get(handover_id)
    if h is None or h["status"] != "pending" or decision not in ("accept", "reject", "cancel"):
        abort(404)
    task = Task.get(h["task_id"])
    link = url_for("review.task_detail", task_id=task.task_id)
    if decision == "cancel":
        if g.user.user_id != h["from_user_id"]:
            abort(403)
        Handover.decide(handover_id, "cancelled")
        flash("Handover cancelled.", "success")
    else:
        if g.user.user_id != h["to_user_id"]:
            abort(403)                                              # only the new owner can accept or reject
        if decision == "accept":
            changes = {"owner_id": g.user.user_id}
            if task.holder_id in (task.owner_id, None) and task.status != "with_client":
                changes["holder_id"] = g.user.user_id
            task.update(g.user.user_id, **changes)
            Handover.decide(handover_id, "accepted")
            notify(h["from_user_id"], f"{g.user.name} accepted the handover: {task.action[:50]}", link)
            flash("You now own this task.", "success")
        else:
            Handover.decide(handover_id, "rejected")
            notify(h["from_user_id"], f"{g.user.name} declined the handover: {task.action[:50]}", link)
            flash("Handover declined.", "success")
    return redirect(request.referrer or url_for("review.handovers"))
