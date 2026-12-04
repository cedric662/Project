"""MEMBER 1 - Personal Settings: sign in with Microsoft (Entra) so your own Inbox and Calendar sync directly.

Once you sign in, the Power Automate + Excel route is no longer used for your mailbox.
"""
from flask import Blueprint, render_template

from ..shared import microsoft
from ..shared.db import query
from ..shared.security import login_required
from flask import g

bp = Blueprint("account", __name__, url_prefix="/settings", template_folder="templates")


@bp.route("/")
@login_required
def settings():
    from .capture_routes import excel_mailbox_owner, excel_sources
    account = microsoft.get_account(g.user.user_id)
    owner = excel_mailbox_owner()
    synced = query("""SELECT COUNT(*) AS n FROM message_sources WHERE mailbox_owner = ?""", (g.user.user_id,), one=True)["n"]
    return render_template("account/settings.html", account=account, configured=microsoft.is_configured(),
                           uses_power_automate=owner == g.user.user_id and bool(excel_sources()["path"]),
                           synced=synced)
