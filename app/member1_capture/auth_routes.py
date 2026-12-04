"""MEMBER 1 - Login, logout and the Users admin page.

The Users page is the REFERENCE CRUD for the whole team: list, create, edit, delete,
each with validation. Other members copy this pattern for their own features.
"""
import re

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..shared.db import execute, query
from ..shared.security import login_required, user_admin_required
from ..shared.users import ROLE_LABELS

bp = Blueprint("auth", __name__, template_folder="templates")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        row = query("SELECT * FROM users WHERE lower(email) = ? AND is_active = 1", (email,), one=True)
        if row is None or not check_password_hash(row["password_hash"], password):
            flash("Wrong email or password.", "error")      # same message for both: don't reveal which
        else:
            csrf = session.get("_csrf")
            session.clear()                                  # new session on login
            session["user_id"] = row["user_id"]
            if csrf:
                session["_csrf"] = csrf
            _nudge_to_connect_microsoft(row["user_id"], row["role"])
            target = request.args.get("next", "")
            return redirect(target if target.startswith("/") and not target.startswith("//") else url_for("home"))
    return render_template("auth/login.html")


def _nudge_to_connect_microsoft(user_id, role):
    """Once Microsoft is set up, each user gets ONE notification inviting them to connect."""
    from ..shared import microsoft
    from ..shared.notify import notify
    if role == "admin" or not microsoft.is_configured() or microsoft.get_account(user_id):
        return
    if not query("SELECT 1 FROM notifications WHERE user_id = ? AND link = '/microsoft/'", (user_id,), one=True):
        notify(user_id, "Connect your Outlook, Teams and Calendar in one click.", "/microsoft/")


@bp.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


# ---------------- Users CRUD ----------------
def _validate_user_form(form, editing_id=None):
    """Returns (clean_values, errors). Validation lives in one place and is reused by create and edit."""
    errors = []
    name = form.get("name", "").strip()
    email = form.get("email", "").strip().lower()
    role = form.get("role", "")
    password = form.get("password", "")
    if not 2 <= len(name) <= 80:
        errors.append("Name must be 2 to 80 characters.")
    if not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", email):
        errors.append("Enter a valid email address.")
    if role not in ROLE_LABELS:
        errors.append("Choose a role.")
    if (editing_id is None or password) and len(password) < 8:
        errors.append("Password must be at least 8 characters.")
    clash = query("SELECT user_id FROM users WHERE lower(email) = ?", (email,), one=True)
    if clash and clash["user_id"] != editing_id:
        errors.append("That email is already used by another account.")
    return {"name": name, "email": email, "role": role, "password": password}, errors


@bp.route("/admin/users")
@user_admin_required
def users():                                                        # READ (list)
    rows = query("SELECT * FROM users ORDER BY is_active DESC, name")
    return render_template("auth/users.html", users=rows)


@bp.route("/admin/users/new", methods=["GET", "POST"])
@user_admin_required
def user_new():                                                     # CREATE
    values = {"name": "", "email": "", "role": "associate"}
    if request.method == "POST":
        values, errors = _validate_user_form(request.form)
        if not errors:
            execute("INSERT INTO users (name, email, password_hash, role) VALUES (?,?,?,?)",
                    (values["name"], values["email"], generate_password_hash(values["password"]), values["role"]))
            flash(f"User {values['name']} created.", "success")
            return redirect(url_for("auth.users"))
        for e in errors:
            flash(e, "error")
    return render_template("auth/user_form.html", values=values, editing=False)


@bp.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST"])
@user_admin_required
def user_edit(user_id):                                             # UPDATE
    row = query("SELECT * FROM users WHERE user_id = ?", (user_id,), one=True)
    if row is None:
        abort(404)
    values = dict(row)
    if request.method == "POST":
        values, errors = _validate_user_form(request.form, editing_id=user_id)
        if not errors:
            execute("UPDATE users SET name = ?, email = ?, role = ? WHERE user_id = ?",
                    (values["name"], values["email"], values["role"], user_id))
            if values["password"]:
                execute("UPDATE users SET password_hash = ? WHERE user_id = ?",
                        (generate_password_hash(values["password"]), user_id))
            flash("User updated.", "success")
            return redirect(url_for("auth.users"))
        for e in errors:
            flash(e, "error")
        values["user_id"] = user_id
    return render_template("auth/user_form.html", values=values, editing=True)


@bp.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
@user_admin_required
def user_toggle(user_id):                                           # UPDATE (deactivate / reactivate)
    if user_id == g.user.user_id:
        flash("You cannot deactivate your own account.", "error")
    else:
        execute("UPDATE users SET is_active = 1 - is_active WHERE user_id = ?", (user_id,))
        flash("Account status changed.", "success")
    return redirect(url_for("auth.users"))


@bp.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@user_admin_required
def user_delete(user_id):                                           # DELETE
    if user_id == g.user.user_id:
        flash("You cannot delete your own account.", "error")
        return redirect(url_for("auth.users"))
    used = query("""SELECT 1 FROM tasks WHERE owner_id = ? OR holder_id = ? OR created_by = ? OR confirmed_by = ?
                    UNION SELECT 1 FROM engagements WHERE manager_id = ?""", (user_id,) * 5, one=True)
    if used:
        flash("This user has tasks or engagements, so the account was deactivated instead of deleted.", "warning")
        execute("UPDATE users SET is_active = 0 WHERE user_id = ?", (user_id,))
    else:
        execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        flash("User deleted.", "success")
    return redirect(url_for("auth.users"))
