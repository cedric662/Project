"""Login session, route guards and CSRF protection. Used by every module."""
import secrets
from functools import wraps

from flask import abort, current_app, flash, g, redirect, request, session, url_for

from .db import query
from .users import make_user


def load_logged_in_user():
    """Runs before every request: puts the logged-in user object in g.user (or None)."""
    g.user = None
    user_id = session.get("user_id")
    if user_id is not None:
        row = query("SELECT * FROM users WHERE user_id = ? AND is_active = 1", (user_id,), one=True)
        if row:
            g.user = make_user(row)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in first.", "warning")
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def manager_required(view):
    """Only users whose class says can_review() (manager, associate director, director)."""
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not g.user.can_review():
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def user_admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not g.user.can_manage_users():
            abort(403)
        return view(*args, **kwargs)
    return wrapped


# --- CSRF: every form carries a secret token so other websites cannot post for the user ---

def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


def check_csrf():
    if not current_app.config.get("CSRF_ENABLED", True):
        return
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not sent or sent != session.get("_csrf"):
            abort(400, "Form expired or invalid (CSRF token missing). Go back, refresh and try again.")
