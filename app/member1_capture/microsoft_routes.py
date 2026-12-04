"""MEMBER 1 - Connect a Microsoft 365 account, choose the Outlook folder, and sync Outlook / Teams.

Setup steps for the team are in docs/CONNECT_MICROSOFT.md.
"""
from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for

from ..shared import microsoft
from ..shared.db import execute
from ..shared.microsoft import GraphClient, GraphError
from ..shared.security import login_required, user_admin_required
from .connectors import GraphMailConnector, TeamsChatConnector
from .pipeline import run_sync

bp = Blueprint("microsoft", __name__, url_prefix="/microsoft", template_folder="templates")


def _callback_url():
    return url_for("microsoft.callback", _external=True)


def _client_or_redirect():
    client = GraphClient.for_user(g.user.user_id)
    if client is None:
        flash("Connect your Microsoft account first.", "warning")
    return client


@bp.route("/")
@login_required
def settings():
    account = microsoft.get_account(g.user.user_id)
    folders, error = [], None
    if account and microsoft.is_configured():
        try:
            folders, _ = GraphClient(g.user.user_id, account).get_pages(
                "/me/mailFolders?$top=100&$select=id,displayName", max_pages=1)
        except GraphError as problem:
            error = str(problem)
    details = microsoft.credentials()
    return render_template("capture/microsoft.html", configured=details is not None, account=account,
                           setup_source=details["source"] if details else None,
                           folders=folders, error=error, callback_url=_callback_url(),
                           folder_name=current_app.config["MS_MAIL_FOLDER"], tag=current_app.config["TEAMS_TAG"],
                           teams_enabled=current_app.config["MS_ENABLE_TEAMS"])


@bp.route("/setup", methods=["POST"])
@user_admin_required
def setup():
    """One-time: an admin or director pastes the app registration details. No terminal commands needed."""
    if request.form.get("clear") == "1":
        microsoft.clear_credentials()
        flash("Microsoft setup removed.", "success")
        return redirect(url_for("microsoft.settings"))
    client_id = request.form.get("client_id", "").strip()
    client_secret = request.form.get("client_secret", "").strip()
    tenant = request.form.get("tenant", "").strip() or "common"
    errors = microsoft.validate_credentials(client_id, client_secret, tenant)
    if errors:
        for e in errors:
            flash(e, "error")
    else:
        microsoft.save_credentials(client_id, client_secret, tenant)
        flash("Saved. Everyone can now connect their Microsoft account in one click.", "success")
    return redirect(url_for("microsoft.settings"))


@bp.route("/connect")
@login_required
def connect():
    if not microsoft.is_configured():
        flash("Microsoft sign-in is not set up on this site yet (an admin adds the Entra app details).", "error")
        return redirect(url_for("account.settings"))
    if request.host.startswith("127.0.0.1"):
        # Microsoft only allows http for the exact word "localhost", and the login session is tied to the host.
        flash("Open the site as http://localhost:5000 (not 127.0.0.1), log in, then sign in with Microsoft.", "warning")
        return redirect(url_for("account.settings"))
    flow = microsoft.start_login(_callback_url())
    session["ms_flow"] = flow
    return redirect(flow["auth_uri"])


@bp.route("/callback")
@login_required
def callback():
    flow = session.pop("ms_flow", None)
    if flow is None:
        flash("The sign-in expired. Please connect again.", "error")
        return redirect(url_for("account.settings"))
    try:
        email = microsoft.finish_login(flow, request.args.to_dict(), g.user.user_id)
        _auto_pick_folder()
        flash(f"Signed in to Microsoft as {email}. Your Inbox and Calendar now sync directly; "
              "the Power Automate files are no longer used for you.", "success")
    except GraphError as problem:
        flash(f"Could not connect: {problem}", "error")
    return redirect(url_for("account.settings"))


def _auto_pick_folder():
    """Nothing to set up: read the whole Inbox (Graph's well-known folder name "inbox").
    Like the Power Automate route, only [TASK] emails go to the AI; the rest just show in the person's Inbox."""
    execute("UPDATE ms_accounts SET mail_folder_id = 'inbox', mail_delta_link = NULL WHERE user_id = ?",
            (g.user.user_id,))


@bp.route("/disconnect", methods=["POST"])
@login_required
def disconnect():
    microsoft.disconnect(g.user.user_id)
    flash("Signed out of Microsoft. Its saved sign-in was deleted; the Power Automate files are used again.", "success")
    return redirect(url_for("account.settings"))


@bp.route("/folder", methods=["POST"])
@login_required
def choose_folder():
    client = _client_or_redirect()
    folder_id = request.form.get("folder_id", "")
    if client:
        try:
            folders, _ = client.get_pages("/me/mailFolders?$top=100&$select=id,displayName", max_pages=1)
            if folder_id not in {f["id"] for f in folders}:
                flash("Choose a folder from the list.", "error")
            else:
                # New folder = new bookmark, so the first sync reads everything already in it.
                execute("UPDATE ms_accounts SET mail_folder_id = ?, mail_delta_link = NULL WHERE user_id = ?",
                        (folder_id, g.user.user_id))
                flash("Folder saved. Sync Outlook will read this folder.", "success")
        except GraphError as problem:
            flash(str(problem), "error")
    return redirect(url_for("microsoft.settings"))


def _sync(connector, label):
    try:
        s = run_sync(connector, g.user.user_id)
        flash(f"{label} sync finished: {s['tasks']} new task(s), {s['updates']} update(s), {s['fyi']} FYI, "
              f"{s['duplicate']} already imported, {s['blocked']} blocked, {s['failed']} failed.", "success")
    except GraphError as problem:
        flash(f"{label} sync failed: {problem}", "error")
    return redirect(url_for("capture.sources"))


@bp.route("/sync/outlook", methods=["POST"])
@login_required
def sync_outlook():
    client = _client_or_redirect()
    if client is None:
        return redirect(url_for("microsoft.settings"))
    return _sync(GraphMailConnector(client), "Outlook")


@bp.route("/sync/teams", methods=["POST"])
@login_required
def sync_teams():
    client = _client_or_redirect()
    if client is None:
        return redirect(url_for("microsoft.settings"))
    if not current_app.config["MS_ENABLE_TEAMS"]:
        flash("Teams sync is switched off (MS_ENABLE_TEAMS).", "warning")
        return redirect(url_for("microsoft.settings"))
    return _sync(TeamsChatConnector(client, current_app.config["TEAMS_TAG"]), "Teams")
