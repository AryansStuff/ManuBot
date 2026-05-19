import sqlite3
import json
from contextlib import contextmanager
from typing import Optional

DB_PATH = "robotics_bot.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock (
    code            TEXT PRIMARY KEY,
    material        TEXT NOT NULL,
    length          REAL NOT NULL,
    factory_edge    INTEGER NOT NULL,
    added_by        TEXT NOT NULL,
    added_at        TEXT NOT NULL DEFAULT (datetime('now')),
    reserved_for    TEXT,          -- request code or NULL
    consumed        INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_stock_material_length
    ON stock(material, length);

CREATE TABLE IF NOT EXISTS requests (
    code                  TEXT PRIMARY KEY,
    designer              TEXT NOT NULL,
    material              TEXT NOT NULL,
    length_per_part       REAL NOT NULL,
    needs_factory_edge    INTEGER NOT NULL,
    quantity              INTEGER NOT NULL,
    drawing_file_id       TEXT,
    drawing_url           TEXT,
    status                TEXT NOT NULL DEFAULT 'open',  -- open|finished|cancelled
    finished_by           TEXT,
    cubby                 TEXT,
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at           TEXT
);

CREATE TABLE IF NOT EXISTS allocations (
    request_code      TEXT NOT NULL,
    stock_code        TEXT NOT NULL,
    parts_from_this   INTEGER NOT NULL,
    PRIMARY KEY (request_code, stock_code)
);

CREATE TABLE IF NOT EXISTS request_dms (
    request_code  TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    channel       TEXT NOT NULL,
    ts            TEXT NOT NULL,
    PRIMARY KEY (request_code, user_id)
);

CREATE TABLE IF NOT EXISTS last_add (
    user_id   TEXT PRIMARY KEY,
    codes     TEXT NOT NULL,        -- JSON array
    at        TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def init():
    with _conn() as c:
        c.executescript(SCHEMA)


@contextmanager
def _conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def add_stock(code, material, length, factory_edge, added_by):
    with _conn() as c:
        c.execute(
            "INSERT INTO stock(code, material, length, factory_edge, added_by) "
            "VALUES (?, ?, ?, ?, ?)",
            (code, material, length, int(factory_edge), added_by),
        )


def delete_stock(codes):
    if not codes:
        return
    with _conn() as c:
        c.executemany("DELETE FROM stock WHERE code = ?", [(x,) for x in codes])


def find_used_codes(codes):
    """Return any of `codes` that are reserved or consumed (so not undoable)."""
    if not codes:
        return []
    qs = ",".join("?" * len(codes))
    with _conn() as c:
        rows = c.execute(
            f"SELECT code FROM stock WHERE code IN ({qs}) "
            f"AND (reserved_for IS NOT NULL OR consumed = 1)",
            codes,
        ).fetchall()
    return [r["code"] for r in rows]


def list_available_stock(material, needs_factory_edge):
    """Available = not reserved, not consumed. Optionally factory-edged."""
    sql = ("SELECT * FROM stock WHERE material = ? "
           "AND reserved_for IS NULL AND consumed = 0")
    params = [material]
    if needs_factory_edge:
        sql += " AND factory_edge = 1"
    sql += " ORDER BY length ASC, code ASC"
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def list_stock(material_filter=None):
    sql = "SELECT * FROM stock WHERE consumed = 0"
    params = []
    if material_filter:
        sql += " AND material = ?"
        params.append(material_filter)
    sql += " ORDER BY material, length"
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]

def create_request(
    code, designer, material, length_per_part, needs_factory_edge,
    quantity, drawing_file_id, drawing_url, allocation,
):
    with _conn() as c:
        c.execute(
            "INSERT INTO requests(code, designer, material, length_per_part, "
            "needs_factory_edge, quantity, drawing_file_id, drawing_url) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (code, designer, material, length_per_part,
             int(needs_factory_edge), quantity, drawing_file_id, drawing_url),
        )
        for a in allocation:
            c.execute(
                "INSERT INTO allocations(request_code, stock_code, parts_from_this) "
                "VALUES (?, ?, ?)",
                (code, a["stock_code"], a["parts_from_this"]),
            )
            c.execute(
                "UPDATE stock SET reserved_for = ? WHERE code = ?",
                (code, a["stock_code"]),
            )


def get_request(code):
    with _conn() as c:
        r = c.execute("SELECT * FROM requests WHERE code = ?", (code,)).fetchone()
        return dict(r) if r else None


def list_open_requests():
    with _conn() as c:
        return [
            dict(r) for r in c.execute(
                "SELECT * FROM requests WHERE status = 'open' ORDER BY created_at"
            ).fetchall()
        ]


def finish_request(code, finished_by, cubby):
    with _conn() as c:
        c.execute(
            "UPDATE requests SET status='finished', finished_by=?, cubby=?, "
            "finished_at=datetime('now') WHERE code = ?",
            (finished_by, cubby, code),
        )


def cancel_request(code):
    with _conn() as c:
        c.execute("UPDATE requests SET status='cancelled' WHERE code = ?", (code,))
        c.execute(
            "UPDATE stock SET reserved_for = NULL "
            "WHERE reserved_for = ?", (code,),
        )
        c.execute("DELETE FROM allocations WHERE request_code = ?", (code,))


def release_allocation(code):
    """Used during !edit before re-allocating."""
    with _conn() as c:
        c.execute(
            "UPDATE stock SET reserved_for = NULL WHERE reserved_for = ?", (code,),
        )
        c.execute("DELETE FROM allocations WHERE request_code = ?", (code,))


def update_request(code, updates, allocation):
    if not updates and not allocation:
        return
    with _conn() as c:
        if updates:
            cols = []
            vals = []
            for k, v in updates.items():
                cols.append(f"{k} = ?")
                vals.append(int(v) if isinstance(v, bool) else v)
            vals.append(code)
            c.execute(f"UPDATE requests SET {', '.join(cols)} WHERE code = ?", vals)
        for a in allocation:
            c.execute(
                "INSERT INTO allocations(request_code, stock_code, parts_from_this) "
                "VALUES (?, ?, ?)",
                (code, a["stock_code"], a["parts_from_this"]),
            )
            c.execute(
                "UPDATE stock SET reserved_for = ? WHERE code = ?",
                (code, a["stock_code"]),
            )


def consume_allocation(code):
    """Mark all stock allocated to this request as consumed."""
    with _conn() as c:
        c.execute(
            "UPDATE stock SET consumed = 1, reserved_for = NULL "
            "WHERE reserved_for = ?", (code,),
        )


def record_request_dm(request_code, user_id, channel, ts):
    with _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO request_dms(request_code, user_id, channel, ts) "
            "VALUES (?, ?, ?, ?)",
            (request_code, user_id, channel, ts),
        )


def get_request_dms(request_code):
    with _conn() as c:
        return [
            (r["user_id"], r["channel"], r["ts"])
            for r in c.execute(
                "SELECT user_id, channel, ts FROM request_dms WHERE request_code = ?",
                (request_code,),
            ).fetchall()
        ]


def find_request_by_dm(channel, ts):
    with _conn() as c:
        r = c.execute(
            "SELECT request_code FROM request_dms WHERE channel = ? AND ts = ?",
            (channel, ts),
        ).fetchone()
        return r["request_code"] if r else None

def record_last_add(user_id, codes):
    with _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO last_add(user_id, codes, at) "
            "VALUES (?, ?, datetime('now'))",
            (user_id, json.dumps(codes)),
        )


def pop_last_add(user_id):
    with _conn() as c:
        r = c.execute(
            "SELECT codes FROM last_add WHERE user_id = ?", (user_id,)
        ).fetchone()
        if r is None:
            return []
        c.execute("DELETE FROM last_add WHERE user_id = ?", (user_id,))
        return json.loads(r["codes"])
