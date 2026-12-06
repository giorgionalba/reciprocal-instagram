"""SQLite storage (spec section 7).

All tables are created up front so later stages (worker, scanner) can build on them.
Timestamps are local-time ISO 8601 strings: the app runs on the user's own computer,
and "today" for the daily limit means the user's today.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

# Account statuses. The spec names them in Spanish; code uses English values.
PENDING = "pending"
QUEUED = "queued"
PROCESSING = "processing"
DONE = "done"
NOT_FOLLOWING = "not_following"  # Instagram already showed "Follow"
NOT_FOUND = "not_found"  # The profile no longer exists
ERROR = "error"

STATUSES = (PENDING, QUEUED, PROCESSING, DONE, NOT_FOLLOWING, NOT_FOUND, ERROR)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS accounts (
    username TEXT PRIMARY KEY,
    followed_since INTEGER,               -- unix seconds, from the export; NULL if unknown
    in_current_export INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT '{PENDING}'
        CHECK (status IN ({", ".join(f"'{s}'" for s in STATUSES)})),
    last_error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS keep_list (
    username TEXT PRIMARY KEY,
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS actions_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    action TEXT NOT NULL,
    result TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS actions_log_created_at ON actions_log (created_at);

CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL CHECK (source IN ('export', 'scan')),
    data_date TEXT NOT NULL,              -- when the data was taken (date or datetime)
    imported_at TEXT NOT NULL,
    following_count INTEGER NOT NULL,
    followers_count INTEGER NOT NULL,
    non_followers_count INTEGER NOT NULL,
    complete INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS queue (
    username TEXT PRIMARY KEY,
    enqueued_at TEXT NOT NULL,
    position INTEGER NOT NULL
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(path: str | Path) -> sqlite3.Connection:
    """Open the database, creating the schema if needed.

    FastAPI may open a per-request connection in one thread and use it in another,
    so the same-thread check is off; each connection still serves a single request.
    """
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn


# --- Queries used by the UI --------------------------------------------------

SORTS = {
    "recent": "followed_since IS NULL, followed_since DESC, username",
    "oldest": "followed_since IS NULL, followed_since ASC, username",
    "name": "username",
}


def _like(query: str) -> str:
    escaped = query.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def non_followers(conn: sqlite3.Connection, query: str = "", sort: str = "recent") -> list[sqlite3.Row]:
    """Accounts in the current list: not following back and not on the keep list."""
    order = SORTS.get(sort, SORTS["recent"])
    return conn.execute(
        f"""
        SELECT a.* FROM accounts a
        WHERE a.in_current_export = 1
          AND a.username NOT IN (SELECT username FROM keep_list)
          AND a.username LIKE ? ESCAPE '\\'
        ORDER BY {order}
        """,
        (_like(query),),
    ).fetchall()


def queueable(conn: sqlite3.Connection, sort: str = "recent") -> list[str]:
    """Usernames "Encolar todas" queues: listed, not kept and not handled yet, in list order."""
    order = SORTS.get(sort, SORTS["recent"])
    return [r[0] for r in conn.execute(
        f"""
        SELECT username FROM accounts
        WHERE in_current_export = 1 AND status = ?
          AND username NOT IN (SELECT username FROM keep_list)
        ORDER BY {order}
        """,
        (PENDING,),
    )]


def count_non_followers(conn: sqlite3.Connection) -> int:
    return conn.execute(
        """
        SELECT COUNT(*) FROM accounts
        WHERE in_current_export = 1 AND username NOT IN (SELECT username FROM keep_list)
        """
    ).fetchone()[0]


def kept_accounts(conn: sqlite3.Connection, query: str = "", sort: str = "recent") -> list[sqlite3.Row]:
    """Accounts the user chose to keep following, with export data when known."""
    order = SORTS.get(sort, SORTS["recent"])
    return conn.execute(
        f"""
        SELECT k.username, k.added_at, a.followed_since FROM keep_list k
        LEFT JOIN accounts a USING (username)
        WHERE k.username LIKE ? ESCAPE '\\'
        ORDER BY {order}
        """,
        (_like(query),),
    ).fetchall()


def count_kept(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM keep_list").fetchone()[0]


def add_to_keep_list(conn: sqlite3.Connection, username: str) -> None:
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO keep_list (username, added_at) VALUES (?, ?)",
            (username.lower(), now()),
        )


def remove_from_keep_list(conn: sqlite3.Connection, username: str) -> None:
    with conn:
        conn.execute("DELETE FROM keep_list WHERE username = ?", (username.lower(),))


def history(conn: sqlite3.Connection, query: str = "") -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM actions_log WHERE username LIKE ? ESCAPE '\\' ORDER BY created_at DESC, id DESC",
        (_like(query),),
    ).fetchall()


def unfollowed_today(conn: sqlite3.Connection) -> int:
    """Successful unfollows since local midnight (drives the daily limit)."""
    today = datetime.now().date().isoformat()
    return conn.execute(
        "SELECT COUNT(*) FROM actions_log WHERE action = 'unfollow' AND result = ? AND created_at >= ?",
        (DONE, today),
    ).fetchone()[0]


def queue_size(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM queue").fetchone()[0]


def latest_import(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM imports WHERE complete = 1 ORDER BY id DESC LIMIT 1"
    ).fetchone()
