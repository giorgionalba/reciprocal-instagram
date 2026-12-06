"""Persistent unfollow queue and the background worker that drains it (spec 6.4).

The queue lives in SQLite (tables ``queue``, ``accounts`` and ``actions_log``), so it
survives restarts. The worker unfollows one account at a time in enqueue order,
goes straight to the next account (the pause is configurable), has no daily limit unless one is configured
and pauses everything on any safety brake (block, challenge, logged out, 3 errors).

All SQL is in the small functions right below so they can move to ``db.py`` as is.
Timestamps are local-time ISO 8601 strings, like the rest of the database.
"""

from __future__ import annotations

import asyncio
import random
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from reciprocal.db import DONE, ERROR, NOT_FOLLOWING, NOT_FOUND, PENDING, PROCESSING, QUEUED
from reciprocal.instagram import Result, Status

UNFOLLOW = "unfollow"  # actions_log.action

# Longest single wait. asyncio timers stall while the computer sleeps, so a wait until
# midnight is split up and the wall clock is checked again after each slice.
RECHECK_SECONDS = 90

# Final account status for each Instagram outcome. Brakes are not here: the account
# goes back to the queue and is retried after the user resumes.
FINAL_STATUS = {
    Status.DONE: DONE,
    Status.ALREADY_NOT_FOLLOWING: NOT_FOLLOWING,
    Status.NOT_FOUND: NOT_FOUND,
    Status.ERROR: ERROR,
}


class PauseReason(StrEnum):
    BLOCKED = "blocked"  # "Try again later" / "Action blocked"
    CHALLENGE = "challenge"  # identity check or security code
    LOGGED_OUT = "logged_out"  # the login screen showed up
    ERRORS = "errors"  # too many consecutive errors
    USER = "user"  # the Pause button
    SCAN = "scan"  # the scanner is using the browser
    DAILY_LIMIT = "daily_limit"  # resumes by itself at local midnight


BRAKES = {
    Status.BLOCKED: PauseReason.BLOCKED,
    Status.CHALLENGE: PauseReason.CHALLENGE,
    Status.LOGGED_OUT: PauseReason.LOGGED_OUT,
}


@dataclass(frozen=True)
class Limits:
    """Conservative defaults from the spec; configurable within those ranges."""

    daily_limit: int | None = None  # None: no daily limit
    min_pause: float = 0
    max_pause: float = 0
    max_consecutive_errors: int = 3


class InstagramClient(Protocol):
    async def unfollow(self, username: str) -> Result: ...


# --- SQL ---------------------------------------------------------------------

def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def enqueue_account(conn: sqlite3.Connection, username: str, now: datetime) -> bool:
    """Append an account to the end of the queue. Returns False if it was already there."""
    with conn:
        if conn.execute("SELECT 1 FROM queue WHERE username = ?", (username,)).fetchone():
            return False
        conn.execute(
            "INSERT INTO queue (username, enqueued_at, position)"
            " VALUES (?, ?, (SELECT COALESCE(MAX(position), 0) + 1 FROM queue))",
            (username, stamp(now)),
        )
        _set_status(conn, username, QUEUED, None, now)
    return True


def enqueue_accounts(conn: sqlite3.Connection, usernames: list[str], now: datetime) -> int:
    """Append several accounts in one transaction, skipping those already queued."""
    added = 0
    with conn:
        queued = {r[0] for r in conn.execute("SELECT username FROM queue")}
        position = conn.execute("SELECT COALESCE(MAX(position), 0) FROM queue").fetchone()[0]
        for username in usernames:
            if username in queued:
                continue
            queued.add(username)
            position += 1
            added += 1
            conn.execute(
                "INSERT INTO queue (username, enqueued_at, position) VALUES (?, ?, ?)",
                (username, stamp(now), position),
            )
            _set_status(conn, username, QUEUED, None, now)
    return added


def cancel_account(conn: sqlite3.Connection, username: str, now: datetime) -> bool:
    """Take an account out of the queue, only while it is still waiting."""
    with conn:
        row = conn.execute("SELECT status FROM accounts WHERE username = ?", (username,)).fetchone()
        if row is not None and row[0] != QUEUED:
            return False
        if not conn.execute("DELETE FROM queue WHERE username = ?", (username,)).rowcount:
            return False
        _set_status(conn, username, PENDING, None, now)
    return True


def next_queued(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT username FROM queue ORDER BY position LIMIT 1").fetchone()
    return row[0] if row else None


def queued_usernames(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT username FROM queue ORDER BY position")]


def queue_size(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM queue").fetchone()[0]


def mark_processing(conn: sqlite3.Connection, username: str, now: datetime) -> None:
    with conn:
        _set_status(conn, username, PROCESSING, None, now)


def finish_account(
    conn: sqlite3.Connection, username: str, status: str, error: str | None, now: datetime
) -> None:
    """Record a final outcome: leave the queue, update the account, log the action."""
    with conn:
        conn.execute("DELETE FROM queue WHERE username = ?", (username,))
        _set_status(conn, username, status, error, now)
        log_action(conn, username, status, now)


def return_to_queue(conn: sqlite3.Connection, username: str, brake: str, now: datetime) -> None:
    """A brake stopped this attempt: keep the account first in line and log why."""
    with conn:
        _set_status(conn, username, QUEUED, None, now)
        log_action(conn, username, brake, now)


def recover_interrupted(conn: sqlite3.Connection, now: datetime) -> None:
    """After a crash, accounts left 'processing' are still queued: retry them."""
    with conn:
        conn.execute(
            "UPDATE accounts SET status = ?, updated_at = ?"
            " WHERE status = ? AND username IN (SELECT username FROM queue)",
            (QUEUED, stamp(now), PROCESSING),
        )


def log_action(conn: sqlite3.Connection, username: str, result: str, now: datetime) -> None:
    conn.execute(
        "INSERT INTO actions_log (username, action, result, created_at) VALUES (?, ?, ?, ?)",
        (username, UNFOLLOW, result, stamp(now)),
    )


def unfollowed_since(conn: sqlite3.Connection, start: datetime) -> int:
    """Successful unfollows since ``start`` (local midnight for the daily limit)."""
    return conn.execute(
        "SELECT COUNT(*) FROM actions_log WHERE action = ? AND result = ? AND created_at >= ?",
        (UNFOLLOW, DONE, stamp(start)),
    ).fetchone()[0]


def recent_results(conn: sqlite3.Connection, limit: int) -> list[tuple[str, str]]:
    """Latest (result, created_at) pairs, newest first."""
    return conn.execute(
        "SELECT result, created_at FROM actions_log WHERE action = ?"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (UNFOLLOW, limit),
    ).fetchall()


def _set_status(
    conn: sqlite3.Connection, username: str, status: str, error: str | None, now: datetime
) -> None:
    conn.execute(
        "INSERT INTO accounts (username, status, last_error, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (username) DO UPDATE SET"
        " status = excluded.status, last_error = excluded.last_error, updated_at = excluded.updated_at",
        (username, status, error, stamp(now)),
    )


# --- Worker ------------------------------------------------------------------

@dataclass(frozen=True)
class Snapshot:
    """What the UI polls: counters and why the queue is not moving, if it isn't."""

    queued: int
    done_today: int
    daily_limit: int | None
    paused: bool  # stopped until resumed (brake, user or scan); not the daily limit
    pause_reason: PauseReason | None  # also DAILY_LIMIT while waiting for tomorrow
    processing: str | None
    next_in: int | None  # seconds until the next unfollow, when one is waiting

    @property
    def limit_reached(self) -> bool:
        return self.daily_limit is not None and self.done_today >= self.daily_limit

    def progress_line(self) -> str:
        """The line under the daily progress bar, with the design's exact copy."""
        if self.pause_reason is PauseReason.DAILY_LIMIT:
            return f"Daily limit reached. Continuing tomorrow with {self.queued:,} queued."
        if self.next_in and not self.paused:
            return f"{self.queued:,} queued · next in {self.next_in} s"
        return f"{self.queued:,} queued"


def _local_now() -> datetime:
    return datetime.now()


class Worker:
    """Drains the queue one account at a time. Run ``run()`` as a background task.

    ``clock``, ``sleep`` and ``rng`` are injectable so tests are fast and deterministic.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        instagram: InstagramClient,
        limits: Limits = Limits(),
        *,
        clock: Callable[[], datetime] = _local_now,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        rng: random.Random | None = None,
    ):
        if not 0 <= limits.min_pause <= limits.max_pause:
            raise ValueError("pauses must satisfy 0 <= min_pause <= max_pause")
        self.conn = conn
        self.instagram = instagram
        self.limits = limits
        self.clock = clock
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._wake = asyncio.Event()
        self._busy = asyncio.Lock()
        self._processing: str | None = None
        self._user_paused = False
        self._scans = 0
        self._brake: PauseReason | None = None
        self._errors = 0
        self._next_at: datetime | None = None
        self._restore()

    def _restore(self) -> None:
        """Pick up where the last run left off, erring on the side of caution."""
        now = self.clock()
        recover_interrupted(self.conn, now)
        recent = recent_results(self.conn, self.limits.max_consecutive_errors)
        if recent:
            # Keep the pause after the last visit, even across a restart.
            self._next_at = datetime.fromisoformat(recent[0][1]) + timedelta(seconds=self._pause())
            # A brake stays on until the user resumes, even across a restart.
            self._brake = BRAKES.get(recent[0][0])
            for result, _ in recent:
                if result != ERROR:
                    break
                self._errors += 1
            if self._errors >= self.limits.max_consecutive_errors:
                self._brake = self._brake or PauseReason.ERRORS

    # Queue operations: return instantly, the worker does the slow part.

    def enqueue(self, username: str) -> bool:
        added = enqueue_account(self.conn, username, self.clock())
        self.wake()
        return added

    def enqueue_all(self, usernames: list[str]) -> int:
        """Queue many accounts at once. Pauses first, so the user can cancel the ones to
        keep before any of them reaches Instagram; Resume starts the queue."""
        self.pause()
        added = enqueue_accounts(self.conn, usernames, self.clock())
        self.wake()
        return added

    def cancel(self, username: str) -> bool:
        return cancel_account(self.conn, username, self.clock())

    def wake(self) -> None:
        """Let the loop re-check the queue (e.g. after enqueuing from another connection)."""
        self._wake.set()

    # Pause / resume.

    def pause(self) -> None:
        self._user_paused = True

    def brake(self, status: Status | str) -> bool:
        """Pause everything because another browser task (the scanner) hit a brake."""
        reason = BRAKES.get(status)
        if reason is None:
            return False
        self._brake = reason
        return True

    def resume(self) -> None:
        """Clear the user pause and any brake. The daily limit still applies."""
        self._user_paused = False
        self._brake = None
        self._errors = 0
        self.wake()

    @asynccontextmanager
    async def paused_for_scan(self) -> AsyncIterator[None]:
        """Hold the queue while the scanner uses the browser; resume it afterwards.

        Waits for an unfollow in progress to finish before handing the browser over.
        """
        self._scans += 1
        try:
            async with self._busy:
                yield
        finally:
            self._scans -= 1
            self.wake()

    # State.

    def pause_reason(self) -> PauseReason | None:
        if self._brake:
            return self._brake
        if self._user_paused:
            return PauseReason.USER
        if self._scans:
            return PauseReason.SCAN
        limit = self.limits.daily_limit
        if limit is not None and self._done_today() >= limit and queue_size(self.conn):
            return PauseReason.DAILY_LIMIT
        return None

    def snapshot(self) -> Snapshot:
        reason = self.pause_reason()
        queued = queue_size(self.conn)
        next_in = None
        if queued and reason is None and self._processing is None and self._next_at:
            next_in = max(0, round((self._next_at - self.clock()).total_seconds())) or None
        return Snapshot(
            queued=queued,
            done_today=self._done_today(),
            daily_limit=self.limits.daily_limit,
            paused=reason not in (None, PauseReason.DAILY_LIMIT),
            pause_reason=reason,
            processing=self._processing,
            next_in=next_in,
        )

    def _done_today(self) -> int:
        midnight = self.clock().replace(hour=0, minute=0, second=0, microsecond=0)
        return unfollowed_since(self.conn, midnight)

    def _pause(self) -> float:
        return self._rng.uniform(self.limits.min_pause, self.limits.max_pause)

    # The loop.

    async def step(self) -> float | None:
        """Process the next account if allowed.

        Returns how many seconds to wait before trying again, or None to wait until
        something changes (empty queue or paused).
        """
        reason = self.pause_reason()
        if reason is PauseReason.DAILY_LIMIT:
            now = self.clock()
            tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            return (tomorrow - now).total_seconds() + 1
        if reason is not None:
            return None
        now = self.clock()
        if self._next_at and now < self._next_at:
            return (self._next_at - now).total_seconds()
        username = next_queued(self.conn)
        if username is None:
            return None
        async with self._busy:
            # Re-check: the scanner may have taken the browser while we waited.
            if self.pause_reason() is not None or next_queued(self.conn) != username:
                return 0
            await self._process(username)
        return 0

    async def _process(self, username: str) -> None:
        self._processing = username
        mark_processing(self.conn, username, self.clock())
        try:
            try:
                result = await self.instagram.unfollow(username)
            except Exception as exc:  # noqa: BLE001 - any failure counts as an error
                result = Result(Status.ERROR, f"Unexpected error: {type(exc).__name__}")
            now = self.clock()
            self._next_at = now + timedelta(seconds=self._pause())
            if result.status in BRAKES:
                self._brake = BRAKES[result.status]
                return_to_queue(self.conn, username, result.status.value, now)
                return
            status = FINAL_STATUS[result.status]
            finish_account(self.conn, username, status, result.message or None, now)
            if status == ERROR:
                self._errors += 1
                if self._errors >= self.limits.max_consecutive_errors:
                    self._brake = PauseReason.ERRORS
            else:
                self._errors = 0
        finally:
            self._processing = None

    async def run(self) -> None:
        """Run forever; cancel the task to stop."""
        while True:
            delay = await self.step()
            if delay == 0:
                continue
            await self._idle(None if delay is None else min(delay, RECHECK_SECONDS))

    async def _idle(self, delay: float | None) -> None:
        waiter = asyncio.ensure_future(self._wake.wait())
        tasks = {waiter}
        if delay is not None:
            tasks.add(asyncio.ensure_future(self._sleep(delay)))
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            self._wake.clear()
