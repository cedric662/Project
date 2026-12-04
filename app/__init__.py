"""App factory: builds the Flask app and plugs in each member's Blueprint."""
import os

from flask import Flask, g, redirect, render_template, send_from_directory, url_for
from jinja2 import ChoiceLoader, FileSystemLoader

from config import Config
from .shared import db
from .shared.security import check_csrf, csrf_token, load_logged_in_user
from .shared.task_model import FLAG_LABELS, STATUS_LABELS
from .shared.users import ROLE_LABELS


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)
    os.makedirs(os.path.dirname(app.config["DATABASE"]), exist_ok=True)

    # ---- Theme (the design). Feature pages only say {% extends "layout.html" %};
    # ---- which layout.html they get is decided here, from config THEME.
    theme_dir = os.path.join(app.root_path, "themes", app.config["THEME"])
    app.jinja_loader = ChoiceLoader([
        FileSystemLoader(os.path.join(theme_dir, "templates")),
        app.jinja_loader,
    ])

    @app.route("/theme/<path:filename>")
    def theme_static(filename):
        return send_from_directory(os.path.join(theme_dir, "static"), filename)

    # ---- Runs on every request
    app.teardown_appcontext(db.close_db)
    app.before_request(load_logged_in_user)
    app.before_request(check_csrf)

    @app.context_processor
    def inject_globals():
        unread = 0
        if g.get("user"):
            row = db.query("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND is_read = 0",
                           (g.user.user_id,), one=True)
            unread = row["n"]
        return {"current_user": g.get("user"), "unread_count": unread}

    # Available in every template, including macros in components.html
    app.jinja_env.globals.update(csrf_token=csrf_token, STATUS_LABELS=STATUS_LABELS,
                                 FLAG_LABELS=FLAG_LABELS, ROLE_LABELS=ROLE_LABELS)

    # ---- One Blueprint per team member
    from .member1_capture.auth_routes import bp as auth_bp
    from .member1_capture.capture_routes import bp as capture_bp
    from .member1_capture.inbox_routes import bp as inbox_bp
    from .member1_capture.settings_routes import bp as account_bp
    from .member1_capture.microsoft_routes import bp as microsoft_bp
    from .member2_review.routes import bp as review_bp
    from .member3_board.routes import bp as board_bp
    from .member3_board.meetings_routes import bp as meetings_bp
    from .member4_engagements.routes import bp as engagements_bp
    for blueprint in (auth_bp, capture_bp, inbox_bp, account_bp, microsoft_bp, review_bp, board_bp, meetings_bp, engagements_bp):
        app.register_blueprint(blueprint)

    # Older databases get new tables / columns added automatically (no need to re-run seed.py).
    with app.app_context():
        if os.path.exists(app.config["DATABASE"]):
            db.upgrade_db()

    @app.before_request
    def _upgrade_once():                       # in case the database file was created after start-up
        if not app.config.get("_DB_UPGRADED") and os.path.exists(app.config["DATABASE"]):
            db.upgrade_db()
            app.config["_DB_UPGRADED"] = True

    # Keep each task's Outlook Calendar event in step with the task (Member 3).
    from .member3_board.calendar import sync_task_event
    from .shared.task_model import Task
    if sync_task_event not in Task.after_update_hooks:
        Task.after_update_hooks.append(sync_task_event)

    @app.route("/")
    def home():
        if g.user is None:
            return redirect(url_for("auth.login"))
        if g.user.is_admin():
            return redirect(url_for("auth.users"))
        return redirect(url_for("board.dashboard"))

    for code in (400, 403, 404):
        app.register_error_handler(code, _error_page)
    return app


def _error_page(error):
    titles = {400: "Bad request", 403: "Not allowed", 404: "Not found"}
    return render_template("error.html", code=error.code, title=titles.get(error.code, "Error"),
                           message=error.description), error.code
