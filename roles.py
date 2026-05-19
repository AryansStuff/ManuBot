"""
Public functions:
    init_from_config()      called once at startup
    is_designer(user_id)
    is_manufacturer(user_id)
    is_admin(user_id)
    add_role(user_id, role)         -> bool (True if newly added)
    remove_role(user_id, role)      -> bool (True if was present)
    list_roles()                    -> dict[str, set[str]]
    manufacturers()                 -> set[str]   (for DMing on request)
"""

import sqlite3
from contextlib import contextmanager

import config
import db

VALID_ROLES = ("designer", "manufacturer", "admin")

SCHEMA = """
CREATE TABLE IF NOT EXISTS roles (
    user_id  TEXT NOT NULL,
    role     TEXT NOT NULL,
    PRIMARY KEY (user_id, role)
);
"""


@contextmanager
def _conn():
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_from_config():
    """Create the table and seed it from config.DESIGNERS / MANUFACTURERS.
    Idempotent — running it again is a no-op."""
    with _conn() as c:
        c.executescript(SCHEMA)
        for u in config.DESIGNERS:
            c.execute(
                "INSERT OR IGNORE INTO roles(user_id, role) VALUES (?, 'designer')",
                (u,),
            )
        for u in config.MANUFACTURERS:
            c.execute(
                "INSERT OR IGNORE INTO roles(user_id, role) VALUES (?, 'manufacturer')",
                (u,),
            )


def _has_role(user_id, role):
    with _conn() as c:
        r = c.execute(
            "SELECT 1 FROM roles WHERE user_id = ? AND role = ?",
            (user_id, role),
        ).fetchone()
        return r is not None


def is_designer(user_id):
    return _has_role(user_id, "designer")


def is_manufacturer(user_id):
    return _has_role(user_id, "manufacturer")


def is_admin(user_id):
    if user_id in config.ADMINS:
        return True
    return _has_role(user_id, "admin")


def manufacturers():
    """All current manufacturers (for DMing on a new request)."""
    with _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM roles WHERE role = 'manufacturer'"
        ).fetchall()
    return {r["user_id"] for r in rows}


def add_role(user_id, role):
    """Add a role. Returns True if newly added, False if already present.
    Raises ValueError on an unknown role name."""
    if role not in VALID_ROLES:
        raise ValueError(
            f"unknown role {role!r}. Valid: {', '.join(VALID_ROLES)}."
        )
    with _conn() as c:
        existing = c.execute(
            "SELECT 1 FROM roles WHERE user_id = ? AND role = ?",
            (user_id, role),
        ).fetchone()
        if existing:
            return False
        c.execute(
            "INSERT INTO roles(user_id, role) VALUES (?, ?)",
            (user_id, role),
        )
        return True


def remove_role(user_id, role):
    """Remove a role. Returns True if it was present.
    Refuses to remove a seed admin (since config.ADMINS overrides anyway)."""
    if role not in VALID_ROLES:
        raise ValueError(
            f"unknown role {role!r}. Valid: {', '.join(VALID_ROLES)}."
        )
    if role == "admin" and user_id in config.ADMINS:
        raise ValueError(
            "that user is a seed admin (set in config.py) and can't be "
            "demoted in-app. Edit config.py and restart if you really need to."
        )
    with _conn() as c:
        cur = c.execute(
            "DELETE FROM roles WHERE user_id = ? AND role = ?",
            (user_id, role),
        )
        return cur.rowcount > 0


def list_roles():
    """Return {role: {user_ids}}. Seed admins are included in 'admin'."""
    out = {r: set() for r in VALID_ROLES}
    with _conn() as c:
        rows = c.execute("SELECT user_id, role FROM roles").fetchall()
    for r in rows:
        out[r["role"]].add(r["user_id"])
    out["admin"] |= set(config.ADMINS)
    return out