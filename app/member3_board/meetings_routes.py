"""MEMBER 3 - Meeting rooms pages. CRUD: meeting rooms (create, list/view, edit, delete)."""
from datetime import datetime, timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from ..shared.db import query
from ..shared.security import login_required
from .meetings import CalendarExcelImporter, Meeting
from .services import CHECKIN_ANSWERS

bp = Blueprint("meetings", __name__, url_prefix="/meetings", template_folder="templates")


def _engagements_for(user):
    if user.sees_all():
        return query("SELECT engagement_id, code, client_name FROM engagements WHERE status = 'active' ORDER BY code")
    return query("""SELECT DISTINCT e.engagement_id, e.code, e.client_name FROM engagements e
                    LEFT JOIN engagement_members m ON m.engagement_id = e.engagement_id
                    WHERE e.status = 'active' AND (m.user_id = ? OR e.manager_id = ?) ORDER BY e.code""",
                 (user.user_id, user.user_id))


def _meeting_or_404(meeting_id, need_edit=False):
    meeting = Meeting.get(meeting_id)
    if meeting is None or not meeting.can_be_seen_by(g.user):
        abort(404)
    if need_edit and not meeting.can_be_edited_by(g.user):
        abort(403)
    return meeting


@bp.route("/")
@login_required
def index():                                                        # READ (list)
    now = datetime.now()
    upcoming = Meeting.list_for(g.user, (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
                                (now + timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S"))
    past = Meeting.list_for(g.user, (now - timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S"),
                            (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"))
    from ..member1_capture.capture_routes import excel_sources
    return render_template("meetings/index.html", upcoming=upcoming, past=list(reversed(past)),
                           engagements=_engagements_for(g.user), calendar_path=excel_sources().get("meetings_path"),
                           default_start=(now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00"))


@bp.route("/new", methods=["POST"])
@login_required
def create():                                                       # CREATE
    values, error = Meeting.validate(request.form)
    if error:
        flash(error, "error")
        return redirect(url_for("meetings.index"))
    meeting_id = Meeting.create(values, g.user.user_id)
    flash("Meeting room created.", "success")
    return redirect(url_for("meetings.room", meeting_id=meeting_id))


@bp.route("/<int:meeting_id>")
@login_required
def room(meeting_id):                                               # READ (one room + its brief)
    meeting = _meeting_or_404(meeting_id)
    return render_template("meetings/room.html", meeting=meeting, brief=meeting.brief(g.user),
                           engagements=_engagements_for(g.user), answers=CHECKIN_ANSWERS,
                           can_edit=meeting.can_be_edited_by(g.user), compact=False)


@bp.route("/<int:meeting_id>/brief")
@login_required
def brief(meeting_id):
    """The same brief, narrow, with no menus: pop it out next to the Teams / Zoom window."""
    meeting = _meeting_or_404(meeting_id)
    return render_template("meetings/brief_popout.html", meeting=meeting, brief=meeting.brief(g.user),
                           answers=CHECKIN_ANSWERS)


@bp.route("/<int:meeting_id>/edit", methods=["POST"])
@login_required
def edit(meeting_id):                                               # UPDATE
    meeting = _meeting_or_404(meeting_id, need_edit=True)
    form = request.form.to_dict()
    if meeting.source == "outlook":                     # time and subject come from Outlook
        form.setdefault("subject", meeting.subject)
        form["start_at"] = meeting.start_at[:16].replace(" ", "T")
        form["end_at"] = (meeting.end_at or "")[:16].replace(" ", "T")
    values, error = Meeting.validate(form)
    if error:
        flash(error, "error")
    else:
        meeting.update(values)
        flash("Meeting room saved.", "success")
    return redirect(url_for("meetings.room", meeting_id=meeting_id))


@bp.route("/<int:meeting_id>/delete", methods=["POST"])
@login_required
def delete(meeting_id):                                             # DELETE
    meeting = _meeting_or_404(meeting_id, need_edit=True)
    meeting.delete()
    flash("Meeting removed." if meeting.source == "manual" else "Meeting hidden here (it stays in Outlook).", "success")
    return redirect(url_for("meetings.index"))


@bp.route("/sync", methods=["POST"])
@login_required
def sync_calendar():
    """Read the Outlook Calendar Excel file that Power Automate keeps up to date."""
    from ..member1_capture.capture_routes import excel_sources
    path = excel_sources().get("meetings_path")
    if not path:
        flash("Set the Outlook Calendar Excel file first (Messages page, Power Automate files).", "error")
        return redirect(url_for("meetings.index"))
    importer = CalendarExcelImporter(path, g.user.user_id)
    s = importer.run()
    flash(f"Calendar: {s['added']} new, {s['updated']} changed, {s['cancelled']} cancelled.", "success")
    for error in importer.errors:
        flash(error, "error")
    return redirect(url_for("meetings.index"))
