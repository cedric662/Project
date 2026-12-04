"""Database helpers used by every module. One SQLite connection per web request."""
import sqlite3
from datetime import datetime

from flask import current_app, g


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row          # rows behave like dicts: row["name"]
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def query(sql, args=(), one=False):
    """Run a SELECT. Always pass values through args (?) - never build SQL with f-strings of user input."""
    rows = get_db().execute(sql, args).fetchall()
    if one:
        return rows[0] if rows else None
    return rows


def execute(sql, args=()):
    """Run an INSERT / UPDATE / DELETE and save it. Returns the new row id for INSERTs."""
    db = get_db()
    cursor = db.execute(sql, args)
    db.commit()
    return cursor.lastrowid


def init_db():
    with current_app.open_resource("schema.sql") as f:
        get_db().executescript(f.read().decode("utf8"))


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def upgrade_db():
    """Bring an older database up to date without wiping it: create tables that are missing and add
    new columns to existing tables (from schema.sql). Runs on every start, does nothing if up to date."""
    import re
    db = get_db()
    exists = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "users" not in exists:
        return                                     # brand new database: seed.py / init_db() makes everything
    with current_app.open_resource("schema.sql") as f:
        schema = f.read().decode("utf8")
    changed = False
    for table, body in re.findall(r"CREATE TABLE (\w+) \((.*?)\n\);", schema, re.S):
        if table not in exists:
            db.executescript(f"CREATE TABLE {table} ({body}\n);")
            for index in re.findall(rf"CREATE INDEX \w+ ON {table}\([^)]*\);", schema):
                db.executescript(index.replace("CREATE INDEX", "CREATE INDEX IF NOT EXISTS"))
            changed = True
            continue
        have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for line in body.split("\n"):
            line = re.sub(r"--.*", "", line).strip().rstrip(",")
            match = re.match(r"(\w+)\s+(TEXT|INTEGER|REAL)\b(.*)", line)
            if not match or match.group(1).upper() in ("PRIMARY", "UNIQUE", "CHECK", "FOREIGN"):
                continue
            column, extra = match.group(1), match.group(3)
            if column in have or ("NOT NULL" in extra and "DEFAULT" not in extra) or "PRIMARY KEY" in extra:
                continue
            if "datetime(" in extra:                   # SQLite won't add a column with a non-constant default
                extra = re.sub(r"DEFAULT\s*\(datetime[^)]*\)\)", "", extra).replace("NOT NULL", "")
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {match.group(2)} {extra}")
            changed = True
    if changed:
        db.commit()
