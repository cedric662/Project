"""MEMBER 1 - The capture pipeline. One message goes through these steps:

   1. duplicate check      (same Message-ID is skipped)
   2. REDACTION GATE       (names, NRIC, amounts... become tokens; blocks the message if anything leaks)
   3. known thread?        yes -> suggest an update to the existing task
                           no  -> extract new tasks
   4. save                 new tasks get status 'suggested' and wait in Member 2's review queue
"""
import re
from datetime import date, datetime

from flask import current_app

from ..shared.db import execute, query
from ..shared.notify import notify
from ..shared.task_model import Task
from .ai_providers import AIError, get_provider
from .redactor import Redactor


def ingest(source, user_id, engagement_id=None, force_ai=False):
    """Process one loaded MessageSource. Returns a small dict describing what happened.
    force_ai=True: a person clicked "Send to Task Hub", so skip the [TASK] tag check."""
    message_id = source.ensure_message_id()
    if query("SELECT 1 FROM message_sources WHERE message_id = ?", (message_id,), one=True):
        if source.mailbox_owner:      # synced before the mailbox had an owner: claim it now
            execute("UPDATE message_sources SET mailbox_owner = ? WHERE message_id = ? AND mailbox_owner IS NULL",
                    (source.mailbox_owner, message_id))
        return {"outcome": "duplicate"}

    # ---- 2. Redaction gate (always before any AI call)
    people = [_display_name(part) for part in (source.sender + "," + source.recipients).split(",")]
    people = [name for name in people if name and "@" not in name and " " in name]
    redacted = Redactor.from_database(extra_people=people).redact(source.parse())
    leaks = Redactor.find_leaks(redacted.text)
    engagement_id = engagement_id or _detect_engagement(source.subject)
    thread_key = source.thread_key()
    # The real text is only for people to read in their own inbox. It is never passed to the AI.
    keep_original = (source.body or "").strip() if current_app.config.get("ORIGINAL_RETENTION_DAYS", 7) else None

    def save_source(status, reason=None, held=0):
        source_id = execute(
            """INSERT INTO message_sources (engagement_id, channel, sender, recipients, sent_at, subject,
                   redacted_body, original_body, mask_counts, message_id, thread_key, status, status_reason,
                   held, mailbox_owner, imported_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (engagement_id, source.channel, source.sender, source.recipients, source.sent_at, source.subject,
             redacted.text, keep_original, redacted.counts(), message_id, thread_key, status, reason,
             held, source.mailbox_owner, user_id))
        for token, original in redacted.mapping.items():
            execute("INSERT INTO redaction_map (source_id, token, original_value) VALUES (?,?,?)",
                    (source_id, token, original))
        return source_id

    # ---- Whole-inbox feed: untagged emails only go to the Inbox, NOT to the AI.
    #      Exception: a reply in a thread that already has a task (e.g. "sent for review") is still checked.
    tag = (current_app.config.get("TASK_TAG") or "").lower()
    if source.needs_tag and not force_ai and tag and tag not in (source.subject or "").lower() \
            and not _tasks_in_thread(thread_key):
        source_id = save_source("fyi", "Inbox only: not sent to the AI (no " + current_app.config["TASK_TAG"] + " tag)",
                                held=1)
        return {"outcome": "inbox", "source_id": source_id}

    if leaks:     # fail closed: never send text that still has sensitive data
        source_id = save_source("blocked", "Redaction check failed: " + ", ".join(leaks) + " still visible")
        return {"outcome": "blocked", "source_id": source_id}

    provider = get_provider(current_app.config)
    today = _reference_date(source.sent_at)

    try:
        # ---- 3a. Follow-up in a thread we already track -> suggest updates, don't duplicate the task
        existing = _tasks_in_thread(thread_key)
        if existing:
            created = 0
            source_id = None
            for task in existing:
                updates = provider.suggest_updates(redacted.text, task["due_date"], today)
                for update in updates:
                    source_id = source_id or save_source("processed", "Follow-up to an existing task")
                    execute("""INSERT INTO task_suggestions (task_id, source_id, field, new_value, reason)
                               VALUES (?,?,?,?,?)""",
                            (task["task_id"], source_id, update["field"], update["new_value"],
                             redacted.restore(update["reason"])))
                    created += 1
            if created:
                return {"outcome": "updates", "source_id": source_id, "count": created}

        # ---- 3b. New conversation -> extract tasks
        result = provider.extract_tasks(redacted.text, today)
    except AIError as error:
        source_id = save_source("failed", str(error))
        return {"outcome": "failed", "source_id": source_id}

    read_by = "Read by " + getattr(provider, "last_used", provider.name)
    if not result["is_actionable"]:
        source_id = save_source("fyi", f"{redacted.restore(result['fyi_reason'] or 'No task found')} ({read_by})")
        return {"outcome": "fyi", "source_id": source_id}

    # ---- 4. Save suggested tasks: the AI only saw tokens; the real names are put back HERE, inside our app
    source_id = save_source("processed", read_by)
    for item in result["tasks"]:
        owner_id = _find_owner(redacted.restore(item["owner"] or ""), source.recipients)
        flags = [f for f in item["flags"] if not (f == "no_owner" and owner_id)]
        if not owner_id and "no_owner" not in flags:
            flags.append("no_owner")
        Task.create(source_id=source_id, engagement_id=engagement_id,
                    action=redacted.restore(item["action"]), owner_id=owner_id, holder_id=owner_id,
                    requested_by=_display_name(source.sender), due_date=item["due_date"],
                    effort_hours=item["effort_hours"], status="suggested", confidence=item["confidence"],
                    flags=",".join(flags), evidence_quote=redacted.restore(item["evidence_quote"]),
                    created_by=user_id)
    manager = query("SELECT manager_id FROM engagements WHERE engagement_id = ?", (engagement_id,), one=True)
    if manager and manager["manager_id"]:
        notify(manager["manager_id"], f"{len(result['tasks'])} new suggested task(s) from: {source.subject[:60]}",
               "/review/")
    return {"outcome": "tasks", "source_id": source_id, "count": len(result["tasks"])}


def run_sync(connector, user_id):
    """Pull everything the connector has and ingest it. Returns counts for the flash message."""
    summary = {"tasks": 0, "updates": 0, "fyi": 0, "inbox": 0, "duplicate": 0, "blocked": 0, "failed": 0}
    for source in connector.fetch_new():
        result = ingest(source, user_id)
        summary[result["outcome"]] += result.get("count", 1) if result["outcome"] in ("tasks", "updates") else 1
    connector.commit()
    summary["file_errors"] = getattr(connector, "errors", [])
    return summary


def purge_expired_originals(days):
    """7-day retention: delete the real email text (and the token -> real value map) once it is older
    than `days`. The redacted text and the tasks are kept. Runs on every sync. Returns rows cleared."""
    cutoff = f"-{int(days)} days"
    cleared = query("""SELECT COUNT(*) AS n FROM message_sources WHERE original_body IS NOT NULL
                       AND imported_at < datetime('now', 'localtime', ?)""", (cutoff,), one=True)["n"]
    if cleared:
        execute("""UPDATE message_sources SET original_body = NULL WHERE original_body IS NOT NULL
                   AND imported_at < datetime('now', 'localtime', ?)""", (cutoff,))
        # Inbox-only emails (no task) keep just a stub so the Excel file doesn't re-import them.
        execute("""UPDATE message_sources SET redacted_body = '(deleted after retention period)'
                   WHERE held = 1 AND original_body IS NULL AND imported_at < datetime('now', 'localtime', ?)""",
                (cutoff,))
    execute("""DELETE FROM redaction_map WHERE source_id IN (SELECT source_id FROM message_sources
               WHERE imported_at < datetime('now', 'localtime', ?))""", (cutoff,))
    return cleared


# ---------------- helpers ----------------
def _reference_date(sent_at):
    """'by Friday' means the Friday after the email was SENT, not after we imported it."""
    try:
        return datetime.strptime(sent_at, "%Y-%m-%d %H:%M:%S").date()
    except (TypeError, ValueError):
        return date.today()


def _detect_engagement(subject):
    """Subjects like '[ENG-001] Bank confirmations' tag the engagement automatically."""
    for code in re.findall(r"\b([A-Z]{2,6}-\d{2,5})\b", subject or ""):
        row = query("SELECT engagement_id FROM engagements WHERE code = ?", (code,), one=True)
        if row:
            return row["engagement_id"]
    return None


def _tasks_in_thread(thread_key):
    if not thread_key:
        return []
    return query("""SELECT t.task_id, t.due_date FROM tasks t
                    JOIN message_sources s ON s.source_id = t.source_id
                    WHERE s.thread_key = ? AND t.status NOT IN ('dismissed', 'done')""", (thread_key,))


def _find_owner(name, recipients):
    """Match the greeting name ('Hi Aly') or the first To: address to a user."""
    name = name.strip()
    if name:
        row = query("SELECT user_id FROM users WHERE is_active = 1 AND lower(name) = lower(?)", (name,), one=True)
        if not row:
            rows = query("SELECT user_id FROM users WHERE is_active = 1 AND lower(name) LIKE lower(?)",
                         (name.split()[0] + " %",))
            row = rows[0] if len(rows) == 1 else None
        if row:
            return row["user_id"]
    for email in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", recipients or ""):
        row = query("SELECT user_id FROM users WHERE is_active = 1 AND lower(email) = lower(?)", (email,), one=True)
        if row:
            return row["user_id"]
    return None


def _display_name(sender):
    return re.sub(r"\s*<[^>]*>", "", sender or "").strip().strip('"') or None
