"""MEMBER 1 - Messages: import, view, re-tag, delete, Sync now, and redaction rules.

CRUD #1: message sources   (create = import/paste, read = list/detail, update = re-tag, delete)
CRUD #2: redaction rules   (extra names to hide before the AI step)
"""
import json
import os
import threading
import time
from datetime import datetime

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from ..shared.db import execute, query
from ..shared.security import login_required, manager_required
from ..shared.task_model import Task
from .connectors import ExcelEmailConnector, FolderDropConnector
from .pipeline import ingest, purge_expired_originals, run_sync
from .sources import ExcelRowSource, NoteSource, TeamsSource, source_for_filename

bp = Blueprint("capture", __name__, url_prefix="/capture", template_folder="templates")

MAX_UPLOAD_BYTES = 2 * 1024 * 1024
OUTCOME_MESSAGES = {
    "tasks": ("success", "Imported. {count} suggested task(s) are waiting in the review queue."),
    "updates": ("success", "Imported. {count} update(s) suggested for an existing task."),
    "fyi": ("info", "Imported, but no task was found (FYI). You can rescue it from the message page."),
    "inbox": ("info", "Saved to the Inbox only (no [TASK] tag), so the AI did not read it."),
    "duplicate": ("warning", "That message was already imported."),
    "blocked": ("error", "Blocked: sensitive data was still visible after redaction, so it was not processed."),
    "failed": ("error", "The AI step failed. The message is saved; add the task by hand."),
}


def _visible_sources():
    """Who sees which message.
    - Emails that went to the AI (task emails): staff see their engagements' and their own imports; directors see all.
    - Inbox-only emails (held = 1, never sent to the AI) are personal: only the mailbox owner and the
      people on the email see them, whatever their role."""
    email = f"%{(g.user.email or '').lower()}%"
    mine = "(s.mailbox_owner = ? OR lower(COALESCE(s.sender, '')) LIKE ? OR lower(COALESCE(s.recipients, '')) LIKE ?)"
    mine_args = [g.user.user_id, email, email]
    if g.user.sees_all():
        return f"(s.held = 0 OR {mine})", mine_args
    team = """(s.imported_by = ? OR s.engagement_id IN
               (SELECT engagement_id FROM engagement_members WHERE user_id = ?)
               OR s.engagement_id IN (SELECT engagement_id FROM engagements WHERE manager_id = ?))"""
    return f"((s.held = 0 AND {team}) OR {mine})", [g.user.user_id] * 3 + mine_args


def _get_source_or_404(source_id):
    where, args = _visible_sources()
    row = query(f"""SELECT s.*, e.code AS engagement_code FROM message_sources s
                    LEFT JOIN engagements e ON e.engagement_id = s.engagement_id
                    WHERE s.source_id = ? AND {where}""", [source_id] + args, one=True)
    if row is None:
        abort(404)
    return row


def _my_engagements():
    if g.user.sees_all():
        return query("SELECT * FROM engagements WHERE status = 'active' ORDER BY code")
    return query("""SELECT * FROM engagements WHERE status = 'active' AND (manager_id = ? OR engagement_id IN
                    (SELECT engagement_id FROM engagement_members WHERE user_id = ?)) ORDER BY code""",
                 (g.user.user_id, g.user.user_id))


@bp.route("/")
@login_required
def sources():                                                     # READ (list)
    where, args = _visible_sources()
    rows = query(f"""SELECT s.*, e.code AS engagement_code,
                        (SELECT COUNT(*) FROM tasks t WHERE t.source_id = s.source_id) AS task_count
                     FROM message_sources s LEFT JOIN engagements e ON e.engagement_id = s.engagement_id
                     WHERE {where} AND s.held = 0 ORDER BY s.source_id DESC""", args)
    owner_id = excel_mailbox_owner()
    owner = query("SELECT name FROM users WHERE user_id = ?", (owner_id,), one=True)
    from .graph_sync import connected_user_ids
    return render_template("capture/sources.html", sources=rows, mailbox_owner=owner["name"] if owner else None,
                           pa_paused=owner_id is not None and owner_id in connected_user_ids(),
                           inbox_dir=current_app.config["INBOX_DIR"], excel_files=excel_sources(), excel_kinds=EXCEL_KINDS,
                           ai_provider=current_app.config["AI_PROVIDER"])


@bp.route("/new", methods=["GET", "POST"])
@login_required
def source_new():                                                  # CREATE
    if request.method == "POST":
        engagement_id = request.form.get("engagement_id", type=int) or None
        upload = request.files.get("file")
        text = request.form.get("text", "").strip()
        kind = request.form.get("kind", "note")
        source = None
        if upload and upload.filename:
            raw = upload.read(MAX_UPLOAD_BYTES + 1)
            if not upload.filename.lower().endswith((".eml", ".txt", ".pdf")):
                flash("Only .eml, .txt or .pdf files are accepted.", "error")
            elif len(raw) > MAX_UPLOAD_BYTES:
                flash("File is too large (2 MB limit).", "error")
            else:
                try:
                    source = source_for_filename(upload.filename).load(raw)
                except Exception:
                    flash("That file could not be read.", "error")
        elif len(text) >= 10:
            source = (TeamsSource() if kind == "teams" else NoteSource()).load(text)
            source.sender = source.sender or g.user.name
        else:
            flash("Upload a file or paste at least 10 characters of text.", "error")

        if source is not None:
            result = ingest(source, g.user.user_id, engagement_id)
            category, message = OUTCOME_MESSAGES[result["outcome"]]
            flash(message.format(count=result.get("count", 0)), category)
            if result.get("source_id"):
                return redirect(url_for("capture.source_detail", source_id=result["source_id"]))
            return redirect(url_for("capture.sources"))
    return render_template("capture/source_new.html", engagements=_my_engagements())


@bp.route("/<int:source_id>")
@login_required
def source_detail(source_id):                                      # READ (one)
    source = _get_source_or_404(source_id)
    tasks = [Task(r) for r in query(Task.SELECT + " WHERE t.source_id = ?", (source_id,))]
    return render_template("capture/source_detail.html", source=source, tasks=tasks,
                           engagements=_my_engagements())


@bp.route("/<int:source_id>/edit", methods=["POST"])
@login_required
def source_edit(source_id):                                        # UPDATE (re-tag engagement)
    _get_source_or_404(source_id)
    engagement_id = request.form.get("engagement_id", type=int) or None
    if engagement_id and not query("SELECT 1 FROM engagements WHERE engagement_id = ?", (engagement_id,), one=True):
        flash("Unknown engagement.", "error")
    else:
        execute("UPDATE message_sources SET engagement_id = ? WHERE source_id = ?", (engagement_id, source_id))
        execute("UPDATE tasks SET engagement_id = ? WHERE source_id = ? AND status = 'suggested'",
                (engagement_id, source_id))
        flash("Engagement updated for this message and its suggested tasks.", "success")
    return redirect(url_for("capture.source_detail", source_id=source_id))


@bp.route("/<int:source_id>/delete", methods=["POST"])
@login_required
def source_delete(source_id):                                      # DELETE
    _get_source_or_404(source_id)
    live = query("SELECT 1 FROM tasks WHERE source_id = ? AND status NOT IN ('suggested','dismissed')",
                 (source_id,), one=True)
    if live:
        flash("This message has confirmed tasks, so it is kept for traceability.", "error")
        return redirect(url_for("capture.source_detail", source_id=source_id))
    execute("DELETE FROM tasks WHERE source_id = ?", (source_id,))
    execute("DELETE FROM message_sources WHERE source_id = ?", (source_id,))
    flash("Message deleted.", "success")
    return redirect(url_for("capture.sources"))


@bp.route("/<int:source_id>/send-to-ai", methods=["POST"])
@login_required
def send_to_ai(source_id):
    """"Send to Task Hub" in the Inbox: an untagged email is now run through redaction + the AI like a [TASK] one."""
    row = _get_source_or_404(source_id)
    back = url_for("inbox.index", id=source_id)
    if not row["held"]:
        flash("This email was already checked for tasks.", "info")
        return redirect(back)
    source = ExcelRowSource(channel=row["channel"])
    source.sender, source.recipients, source.subject = row["sender"] or "", row["recipients"] or "", row["subject"] or ""
    source.sent_at, source.message_id, source.mailbox_owner = row["sent_at"], row["message_id"], row["mailbox_owner"]
    source.body = row["original_body"] or row["redacted_body"]    # after 7 days only the masked text is left
    execute("DELETE FROM redaction_map WHERE source_id = ?", (source_id,))
    execute("DELETE FROM message_sources WHERE source_id = ?", (source_id,))
    result = ingest(source, g.user.user_id, row["engagement_id"], force_ai=True)
    category, message = OUTCOME_MESSAGES[result["outcome"]]
    flash(message.format(count=result.get("count", 0)), category)
    return redirect(url_for("inbox.index", id=result["source_id"]) if result.get("source_id") else back)


@bp.route("/<int:source_id>/rescue", methods=["POST"])
@login_required
def source_rescue(source_id):
    """The AI said 'FYI' but a person disagrees: make a task from it by hand."""
    source = _get_source_or_404(source_id)
    action = request.form.get("action", "").strip()
    if len(action) < 5:
        flash("Describe the task in at least 5 characters.", "error")
    else:
        Task.create(source_id=source_id, engagement_id=source["engagement_id"], action=action[:200],
                    status="suggested", confidence=1.0, flags="no_owner,no_due_date",
                    requested_by=source["sender"], created_by=g.user.user_id)
        execute("UPDATE message_sources SET status = 'processed', status_reason = 'Rescued by a person' WHERE source_id = ?",
                (source_id,))
        flash("Task added to the review queue.", "success")
    return redirect(url_for("capture.source_detail", source_id=source_id))


# ---------------- Excel files from Power Automate ----------------
EXCEL_KINDS = {
    "path": "Outlook emails",            # key "path" kept so older settings files still work
    "meetings_path": "Outlook Calendar",
}


def _excel_setting_file():
    return os.path.join(os.path.dirname(current_app.config["DATABASE"]), "excel_source.json")


def excel_sources():
    """{'path': emails file, 'meetings_path': calendar file}. Config (env) wins for the email file."""
    try:
        with open(_excel_setting_file(), encoding="utf8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    if current_app.config.get("EMAIL_EXCEL_PATH"):
        saved["path"] = current_app.config["EMAIL_EXCEL_PATH"]
    return {key: saved.get(key, "") for key in EXCEL_KINDS}


def excel_source_path():
    return excel_sources()["path"]


def _set_mailbox_owner(user_id):
    """Save who owns the Power Automate mailbox, and give them any emails synced before an owner was set."""
    try:
        with open(_excel_setting_file(), encoding="utf8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    saved["owner_user_id"] = user_id
    with open(_excel_setting_file(), "w", encoding="utf8") as f:
        json.dump(saved, f)
    execute("UPDATE message_sources SET mailbox_owner = ? WHERE mailbox_owner IS NULL AND held = 1", (user_id,))
    return user_id


def excel_mailbox_owner():
    """The user whose Outlook the email flow copies: whoever saved the email file path on the Capture page."""
    try:
        with open(_excel_setting_file(), encoding="utf8") as f:
            return json.load(f).get("owner_user_id")
    except (OSError, ValueError):
        return None


@bp.route("/excel-source", methods=["POST"])
@manager_required
def excel_source():
    saved = excel_sources()
    problems = []
    for key, label in EXCEL_KINDS.items():
        if key not in request.form:
            continue
        path = request.form.get(key, "").strip().strip('"')
        if path and not path.lower().endswith(".xlsx"):
            problems.append(f"{label}: give the full path of an .xlsx file.")
        elif path and not os.path.isfile(path):
            problems.append(f"{label}: file not found on this computer. Check OneDrive has synced it.")
        else:
            saved[key] = path
    if "path" in request.form and not problems:
        saved["owner_user_id"] = g.user.user_id          # the person who set it up = the mailbox owner
        # Emails synced before an owner was set belonged to nobody: give them to the new owner.
        execute("UPDATE message_sources SET mailbox_owner = ? WHERE mailbox_owner IS NULL AND held = 1",
                (g.user.user_id,))
    else:
        saved["owner_user_id"] = excel_mailbox_owner()
    with open(_excel_setting_file(), "w", encoding="utf8") as f:
        json.dump(saved, f)
    for problem in problems:
        flash(problem, "error")
    if not problems:
        flash("Saved. Sync now reads these files.", "success")
    return redirect(url_for("capture.sources"))


def _flash_summary(label, s):
    flash(f"{label}: {s['tasks']} new task(s), {s['updates']} update(s), {s['fyi']} FYI, {s['inbox']} to Inbox only, "
          f"{s['duplicate']} already imported, {s['blocked']} blocked, {s['failed']} failed.", "success")
    for error in s["file_errors"]:
        flash(f"Could not read {error}", "error")


def sync_everything(user_id):
    """One sync of every source. Used by Sync now and auto sync.
      - the inbox folder (sample files)
      - people who signed in with Microsoft on the Settings page: their Inbox + Calendar, directly
      - the Power Automate Excel files, UNLESS their owner signed in with Microsoft (then they are skipped)
    Returns ([(label, summary), ...], calendar summary or None, messages to show)."""
    from .graph_sync import connected_user_ids, sync_microsoft_accounts
    results = [("Inbox folder", run_sync(FolderDropConnector(current_app.config["INBOX_DIR"]), user_id))]
    notes, calendar = [], None

    graph_results, graph_calendar, graph_errors = sync_microsoft_accounts()
    results += graph_results
    notes += graph_errors
    if graph_results:
        calendar = graph_calendar

    files = excel_sources()
    owner = excel_mailbox_owner()
    if (files["path"] or files["meetings_path"]) and owner is not None and owner in connected_user_ids():
        notes.append("Power Automate files skipped: their owner now signs in with Microsoft directly.")
        return results, calendar, notes
    if files["path"]:
        if owner is None:                     # nobody claimed the mailbox yet: the first person to sync it owns it
            owner = _set_mailbox_owner(user_id)
        results.append(("Outlook emails", run_sync(ExcelEmailConnector(files["path"], mailbox_owner=owner), user_id)))
    if files["meetings_path"]:
        from ..member3_board.meetings import CalendarExcelImporter
        importer = CalendarExcelImporter(files["meetings_path"], user_id)
        summary = importer.run()
        calendar = {k: (calendar or {}).get(k, 0) + summary[k] for k in summary}
        notes += importer.errors
    return results, calendar, notes


@bp.route("/sync", methods=["POST"])
@login_required
def sync_now():
    """The Sync now button."""
    results, calendar, notes = sync_everything(g.user.user_id)
    for label, summary in results:
        _flash_summary(label, summary)
    if calendar is not None:
        flash(f"Outlook Calendar: {calendar['added']} new meeting(s), {calendar['updated']} changed, "
              f"{calendar['cancelled']} cancelled.", "success")
    for note in notes:
        flash(note, "info" if note.startswith("Power Automate files skipped") else "error")
    back = request.form.get("next", "")
    if back.startswith("/") and not back.startswith("//"):     # only pages on this site
        return redirect(back)
    return redirect(url_for("capture.sources"))


# ---------------- Auto sync (called by static/js/autosync.js every AUTO_SYNC_SECONDS) ----------------
_auto_lock = threading.Lock()
_auto_state = {"ran_at": 0.0, "label": None}


@bp.route("/sync/auto.json", methods=["POST"])
@login_required
def sync_auto():
    """Quiet sync for the browser timer. Many open tabs share one run: if a sync ran recently, skip."""
    every = current_app.config.get("AUTO_SYNC_SECONDS", 180)
    if not every:
        return jsonify(enabled=False)
    if time.time() - _auto_state["ran_at"] < every - 15 or not _auto_lock.acquire(blocking=False):
        return jsonify(enabled=True, skipped=True, last=_auto_state["label"], messages=0, tasks=0, meetings=0)
    try:
        results, calendar, _errors = sync_everything(g.user.user_id)
        _auto_state.update(ran_at=time.time(), label=datetime.now().strftime("%H:%M"))
    finally:
        _auto_lock.release()
    new_messages = sum(s[k] for _, s in results for k in ("tasks", "updates", "fyi", "inbox", "blocked", "failed"))
    new_tasks = sum(s["tasks"] for _, s in results)
    meetings = sum(calendar[k] for k in ("added", "updated", "cancelled")) if calendar else 0
    return jsonify(enabled=True, skipped=False, last=_auto_state["label"],
                   messages=new_messages, tasks=new_tasks, meetings=meetings)


# ---------------- Redaction rules CRUD ----------------
RULE_LABELS = ("CLIENT", "PROJECT", "PERSON", "OTHER")


def _validate_rule(form, editing_id=None):
    term = form.get("term", "").strip()
    label = form.get("label", "")
    errors = []
    if not 3 <= len(term) <= 80:
        errors.append("The word or name must be 3 to 80 characters.")
    if label not in RULE_LABELS:
        errors.append("Choose a type.")
    clash = query("SELECT rule_id FROM redaction_rules WHERE lower(term) = lower(?)", (term,), one=True)
    if clash and clash["rule_id"] != editing_id:
        errors.append("That word is already on the list.")
    return term, label, errors


@bp.route("/rules", methods=["GET", "POST"])
@manager_required
def rules():                                                       # READ + CREATE
    if request.method == "POST":
        term, label, errors = _validate_rule(request.form)
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            execute("INSERT INTO redaction_rules (term, label, created_by) VALUES (?,?,?)",
                    (term, label, g.user.user_id))
            flash(f'"{term}" will now be hidden from the AI.', "success")
        return redirect(url_for("capture.rules"))
    rows = query("""SELECT r.*, u.name AS created_by_name FROM redaction_rules r
                    LEFT JOIN users u ON u.user_id = r.created_by ORDER BY r.term""")
    return render_template("capture/rules.html", rules=rows, labels=RULE_LABELS)


@bp.route("/rules/<int:rule_id>/edit", methods=["POST"])
@manager_required
def rule_edit(rule_id):                                            # UPDATE
    term, label, errors = _validate_rule(request.form, editing_id=rule_id)
    if errors:
        for e in errors:
            flash(e, "error")
    else:
        execute("UPDATE redaction_rules SET term = ?, label = ? WHERE rule_id = ?", (term, label, rule_id))
        flash("Rule updated.", "success")
    return redirect(url_for("capture.rules"))


@bp.route("/rules/<int:rule_id>/delete", methods=["POST"])
@manager_required
def rule_delete(rule_id):                                          # DELETE
    execute("DELETE FROM redaction_rules WHERE rule_id = ?", (rule_id,))
    flash("Rule removed.", "success")
    return redirect(url_for("capture.rules"))
