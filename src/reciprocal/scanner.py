"""Reserve daily scan attempts and publish only complete snapshots."""

import asyncio
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from .instagram import InstagramSession, ScanStopped


@dataclass(frozen=True)
class Progress:
    kind: str
    read: int
    total: int

    @property
    def message(self) -> str:
        label = "following" if self.kind == "following" else "followers"
        return f"Reading {label}: {self.read:,} of {self.total:,}"


@dataclass(frozen=True)
class ScanResult:
    reason: str
    following: frozenset[str] = frozenset()
    followers: frozenset[str] = frozenset()
    # Accounts the profile counts but the dialog never showed, per list.
    missing: tuple[tuple[str, int], ...] = ()

    @property
    def warning(self) -> str | None:
        """Describe accounts missing from the lists shown by Instagram."""
        labels = {
            "followers": ("follower", "followers"),
            "following": ("followed account", "followed accounts"),
        }
        parts = [
            f"{n:,} {labels[kind][n != 1]}" for kind, n in self.missing if n > 0 and kind in labels
        ]
        if not parts:
            return None
        return f"Instagram did not show {' and '.join(parts)}"


def reserve_scan(conn: sqlite3.Connection, started: datetime):
    stamp = started.isoformat(timespec="seconds")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        attempts = conn.execute(
            "SELECT count(*) FROM imports WHERE source='scan' AND date(imported_at)=?",
            (started.date().isoformat(),),
        ).fetchone()[0]
        if attempts >= 2:
            return None
        return conn.execute(
            """INSERT INTO imports (source, data_date, imported_at, following_count,
               followers_count, non_followers_count, complete) VALUES ('scan', ?, ?, 0, 0, 0, 0)""",
            (stamp, stamp),
        ).lastrowid


def publish_scan(conn: sqlite3.Connection, attempt, result, finished):
    stamp = finished.isoformat(timespec="seconds")
    difference = result.following - result.followers
    with conn:
        conn.execute("UPDATE accounts SET in_current_export=0")
        conn.executemany(
            """INSERT INTO accounts (username, in_current_export, updated_at) VALUES (?, 1, ?)
               ON CONFLICT(username) DO UPDATE SET in_current_export=1, updated_at=excluded.updated_at""",
            ((name, stamp) for name in difference),
        )
        conn.execute(
            """UPDATE imports SET complete=1, data_date=?, following_count=?, followers_count=?,
               non_followers_count=? WHERE id=?""",
            (stamp, len(result.following), len(result.followers), len(difference), attempt),
        )


class Scanner:
    """One instance per local app. The async queue hook receives (scanning, reason)."""

    def __init__(self, conn: sqlite3.Connection, session: InstagramSession, queue_hook=None,
                 clock=datetime.now, sleep=asyncio.sleep):
        self.conn = conn
        self.session = session
        self.queue_hook = queue_hook
        self.clock = clock
        self.sleep = sleep
        self.running = False
        self.progress = None
        self._last: dict[str, Progress] = {}
        self._cancelled = asyncio.Event()

    def cancel(self):
        self._cancelled.set()

    def _progress(self, kind, read, total):
        self.progress = Progress(kind, read, total)
        self._last[kind] = self.progress

    async def run(self):
        if self.running:
            return ScanResult("busy")
        attempt = reserve_scan(self.conn, self.clock())
        if attempt is None:
            return ScanResult("daily_limit")
        self.running = True
        self.progress = None
        self._last = {}
        self._cancelled.clear()
        reason = "incomplete"
        try:
            if self.queue_hook:
                await self.queue_hook(True, None)
            following, followers = await self.session.scan(
                self._cancelled.is_set, self._progress, self.sleep
            )
            if self._cancelled.is_set():
                raise ScanStopped("cancelled")
            missing = tuple((k, max(0, p.total - p.read)) for k, p in self._last.items())
            result = ScanResult("complete", frozenset(following), frozenset(followers), missing)
            publish_scan(self.conn, attempt, result, self.clock())
            reason = result.reason
            return result
        except ScanStopped as stopped:
            reason = stopped.reason
            return ScanResult(reason)
        finally:
            try:
                if self.queue_hook:
                    await self.queue_hook(False, reason)
            finally:
                self.running = False
