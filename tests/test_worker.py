"""Queue, limits and brakes with a fake Instagram client, clock and sleep."""

import asyncio
import random
import sqlite3
from datetime import datetime, timedelta

import pytest

from reciprocal import worker as w
from reciprocal.instagram import Result, Status
from reciprocal.worker import Limits, PauseReason, Worker

# Mirrors the tables worker.py uses (spec section 7); db.py owns the real schema.
SCHEMA = """
CREATE TABLE accounts (
    username TEXT PRIMARY KEY,
    followed_since INTEGER,
    in_current_export INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
        ('pending', 'queued', 'processing', 'done', 'not_following', 'not_found', 'error')),
    last_error TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE actions_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    action TEXT NOT NULL,
    result TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE queue (
    username TEXT PRIMARY KEY,
    enqueued_at TEXT NOT NULL,
    position INTEGER NOT NULL
);
"""

START = datetime(2026, 12, 4, 10, 0, 0)


class Clock:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class FakeInstagram:
    """Returns scripted outcomes (default: done) and records who it visited."""

    def __init__(self, outcomes=None):
        self.outcomes = dict(outcomes or {})
        self.calls = []

    async def unfollow(self, username):
        self.calls.append(username)
        outcome = self.outcomes.get(username, Status.DONE)
        if isinstance(outcome, list):
            outcome = outcome.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return Result(outcome, "motivo" if outcome == Status.ERROR else "")


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "test.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    yield path, conn
    conn.close()


@pytest.fixture
def clock():
    return Clock()


def make(conn, clock, instagram=None, **limits):
    return Worker(conn, instagram or FakeInstagram(), Limits(**limits), clock=clock, rng=random.Random(0))


def status(conn, username):
    return conn.execute("SELECT status, last_error FROM accounts WHERE username = ?", (username,)).fetchone()


async def drain(worker, clock, steps=100):
    """Run steps, jumping the fake clock over every wait, until the worker goes idle."""
    for _ in range(steps):
        delay = await worker.step()
        if delay is None:
            return
        clock.advance(delay)
    raise AssertionError("worker never went idle")


@pytest.mark.asyncio
async def test_enqueue_is_instant_and_fifo(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig)
    for name in ["c", "a", "b"]:
        assert worker.enqueue(name)
    assert not worker.enqueue("a")  # no duplicates
    assert ig.calls == []
    assert status(conn, "a")[0] == "queued"
    assert worker.snapshot().queued == 3

    await drain(worker, clock)
    assert ig.calls == ["c", "a", "b"]
    assert [status(conn, n)[0] for n in "abc"] == ["done", "done", "done"]
    assert worker.snapshot().queued == 0
    assert worker.snapshot().done_today == 3


@pytest.mark.asyncio
async def test_random_pause_between_unfollows(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig, min_pause=2, max_pause=2)
    worker.enqueue("a")
    worker.enqueue("b")
    assert await worker.step() == 0
    wait = await worker.step()
    assert wait == 2
    assert ig.calls == ["a"]
    assert worker.snapshot().next_in == round(wait)
    clock.advance(wait - 1)
    assert await worker.step() == pytest.approx(1)
    clock.advance(1)
    assert await worker.step() == 0
    assert ig.calls == ["a", "b"]


@pytest.mark.asyncio
async def test_pause_survives_restart(db, clock):
    path, conn = db
    worker = make(conn, clock, min_pause=2, max_pause=2)
    worker.enqueue("a")
    worker.enqueue("b")
    await worker.step()
    clock.advance(0.5)
    restarted = make(sqlite3.connect(path), clock, min_pause=2, max_pause=2)
    assert await restarted.step() == pytest.approx(1.5)


@pytest.mark.asyncio
async def test_cancel_only_while_queued(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig)
    worker.enqueue("a")
    worker.enqueue("b")
    assert worker.cancel("b")
    assert status(conn, "b")[0] == "pending"
    assert not worker.cancel("b")
    await drain(worker, clock)
    assert ig.calls == ["a"]
    assert not worker.cancel("a")  # already done
    assert status(conn, "a")[0] == "done"


@pytest.mark.asyncio
async def test_cannot_cancel_while_processing(db, clock):
    _, conn = db
    seen = {}

    class Slow(FakeInstagram):
        async def unfollow(self, username):
            seen["cancelled"] = worker.cancel(username)
            seen["snapshot"] = worker.snapshot()
            return await super().unfollow(username)

    worker = make(conn, clock, Slow())
    worker.enqueue("a")
    await worker.step()
    assert seen["cancelled"] is False
    assert seen["snapshot"].processing == "a"
    assert status(conn, "a")[0] == "done"


@pytest.mark.asyncio
async def test_queue_survives_restart(db, clock):
    path, conn = db
    worker = make(conn, clock)
    for name in ["x", "y", "z"]:
        worker.enqueue(name)
    conn.close()

    ig = FakeInstagram()
    restarted = make(sqlite3.connect(path), clock, ig)
    assert restarted.snapshot().queued == 3
    await drain(restarted, clock)
    assert ig.calls == ["x", "y", "z"]


@pytest.mark.asyncio
async def test_crash_mid_unfollow_is_retried(db, clock):
    path, conn = db
    worker = make(conn, clock)
    worker.enqueue("a")
    w.mark_processing(conn, "a", clock())  # the app died here
    conn.close()

    conn = sqlite3.connect(path)
    ig = FakeInstagram()
    restarted = make(conn, clock, ig)
    assert status(conn, "a")[0] == "queued"
    await drain(restarted, clock)
    assert ig.calls == ["a"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected", [
    (Status.DONE, "done"),
    (Status.ALREADY_NOT_FOLLOWING, "not_following"),
    (Status.NOT_FOUND, "not_found"),
    (Status.ERROR, "error"),
])
async def test_status_mapping_and_log(db, clock, outcome, expected):
    _, conn = db
    worker = make(conn, clock, FakeInstagram({"a": outcome}))
    worker.enqueue("a")
    await worker.step()
    assert status(conn, "a")[0] == expected
    assert status(conn, "a")[1] == ("motivo" if expected == "error" else None)
    assert conn.execute("SELECT username, action, result FROM actions_log").fetchall() == [
        ("a", "unfollow", expected)
    ]
    assert w.queue_size(conn) == 0


@pytest.mark.asyncio
async def test_only_successful_unfollows_count_toward_limit(db, clock):
    _, conn = db
    worker = make(conn, clock, FakeInstagram({"a": Status.ALREADY_NOT_FOLLOWING}))
    worker.enqueue("a")
    worker.enqueue("b")
    await drain(worker, clock)
    assert worker.snapshot().done_today == 1


@pytest.mark.asyncio
async def test_daily_limit_waits_for_tomorrow(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig, daily_limit=2, min_pause=2, max_pause=2)
    for name in "abcd":
        worker.enqueue(name)
    for _ in range(3):
        clock.advance(await worker.step())
    assert ig.calls == ["a", "b"]

    snap = worker.snapshot()
    assert snap.limit_reached and not snap.paused
    assert snap.pause_reason is PauseReason.DAILY_LIMIT
    assert snap.progress_line() == "Daily limit reached. Continuing tomorrow with 2 queued."

    wait = await worker.step()
    assert clock() + timedelta(seconds=wait) > datetime(2026, 12, 5)
    assert ig.calls == ["a", "b"]  # nothing lost, nothing done
    assert w.queued_usernames(conn) == ["c", "d"]

    clock.advance(wait)  # next day
    assert worker.snapshot().pause_reason is None
    assert worker.snapshot().done_today == 0
    await drain(worker, clock)
    assert ig.calls == ["a", "b", "c", "d"]


@pytest.mark.asyncio
async def test_daily_limit_counts_across_restart(db, clock):
    path, conn = db
    worker = make(conn, clock, daily_limit=2, min_pause=2, max_pause=2)
    for name in "abc":
        worker.enqueue(name)
    for _ in range(3):
        clock.advance(await worker.step())
    ig = FakeInstagram()
    restarted = make(sqlite3.connect(path), clock, ig, daily_limit=2)
    assert restarted.snapshot().pause_reason is PauseReason.DAILY_LIMIT
    assert (await restarted.step()) > 0
    assert ig.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,reason", [
    (Status.BLOCKED, PauseReason.BLOCKED),
    (Status.CHALLENGE, PauseReason.CHALLENGE),
    (Status.LOGGED_OUT, PauseReason.LOGGED_OUT),
])
async def test_brakes_pause_everything(db, clock, outcome, reason):
    path, conn = db
    ig = FakeInstagram({"a": [outcome, Status.DONE]})
    worker = make(conn, clock, ig)
    worker.enqueue("a")
    worker.enqueue("b")
    await drain(worker, clock)
    assert ig.calls == ["a"]
    snap = worker.snapshot()
    assert snap.paused and snap.pause_reason is reason
    # The account stays first in line, nothing is lost.
    assert status(conn, "a")[0] == "queued"
    assert w.queued_usernames(conn) == ["a", "b"]

    # Still braked after a restart.
    restarted = make(sqlite3.connect(path), clock, ig)
    assert restarted.snapshot().pause_reason is reason
    assert await restarted.step() is None

    restarted.resume()
    await drain(restarted, clock)
    assert ig.calls == ["a", "a", "b"]
    assert restarted.snapshot().pause_reason is None


@pytest.mark.asyncio
async def test_three_consecutive_errors_pause(db, clock):
    path, conn = db
    ig = FakeInstagram({"a": Status.ERROR, "b": Status.ERROR, "c": RuntimeError("boom")})
    worker = make(conn, clock, ig)
    for name in "abcd":
        worker.enqueue(name)
    await drain(worker, clock)
    assert ig.calls == ["a", "b", "c"]
    assert worker.snapshot().pause_reason is PauseReason.ERRORS
    assert status(conn, "c") == ("error", "Unexpected error: RuntimeError")
    assert make(sqlite3.connect(path), clock).snapshot().pause_reason is PauseReason.ERRORS

    worker.resume()
    await drain(worker, clock)
    assert ig.calls == ["a", "b", "c", "d"]


@pytest.mark.asyncio
async def test_success_resets_error_streak(db, clock):
    _, conn = db
    ig = FakeInstagram({"a": Status.ERROR, "b": Status.ERROR, "d": Status.ERROR, "e": Status.ERROR})
    worker = make(conn, clock, ig)
    for name in "abcdef":
        worker.enqueue(name)
    await drain(worker, clock)
    assert ig.calls == list("abcdef")
    assert worker.snapshot().pause_reason is None


@pytest.mark.asyncio
async def test_user_pause_and_resume(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig)
    worker.enqueue("a")
    worker.pause()
    assert await worker.step() is None
    snap = worker.snapshot()
    assert snap.paused and snap.pause_reason is PauseReason.USER
    assert ig.calls == []
    worker.enqueue("b")  # enqueuing still works while paused
    worker.resume()
    await drain(worker, clock)
    assert ig.calls == ["a", "b"]


@pytest.mark.asyncio
async def test_scan_holds_the_queue(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig)
    worker.enqueue("a")
    worker.pause()
    async with worker.paused_for_scan():
        worker.resume()  # the user's resume does not interrupt a scan
        assert worker.snapshot().pause_reason is PauseReason.SCAN
        assert await worker.step() is None
    assert worker.snapshot().pause_reason is None
    await drain(worker, clock)
    assert ig.calls == ["a"]


@pytest.mark.asyncio
async def test_scan_waits_for_unfollow_in_progress(db, clock):
    _, conn = db
    release = asyncio.Event()
    order = []

    class Slow(FakeInstagram):
        async def unfollow(self, username):
            await release.wait()
            order.append("unfollow")
            return await super().unfollow(username)

    worker = make(conn, clock, Slow())
    worker.enqueue("a")
    step = asyncio.create_task(worker.step())
    await asyncio.sleep(0)

    async def scan():
        async with worker.paused_for_scan():
            order.append("scan")

    scanning = asyncio.create_task(scan())
    await asyncio.sleep(0)
    assert order == []
    release.set()
    await asyncio.gather(step, scanning)
    assert order == ["unfollow", "scan"]


@pytest.mark.asyncio
async def test_run_loop_processes_and_wakes_on_enqueue(db, clock):
    _, conn = db
    ig = FakeInstagram()
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock.advance(seconds)

    worker = Worker(conn, ig, Limits(min_pause=2, max_pause=2), clock=clock, sleep=fake_sleep, rng=random.Random(0))
    task = asyncio.create_task(worker.run())
    try:
        worker.enqueue("a")
        worker.enqueue("b")
        for _ in range(50):
            await asyncio.sleep(0)
            if ig.calls == ["a", "b"]:
                break
        assert ig.calls == ["a", "b"]
        assert len(sleeps) == 1 and sleeps[0] == 2
    finally:
        task.cancel()


def test_progress_line_while_waiting(db, clock):
    _, conn = db
    snap = w.Snapshot(queued=3, done_today=1, daily_limit=50, paused=False,
                      pause_reason=None, processing=None, next_in=42)
    assert snap.progress_line() == "3 queued · next in 42 s"


def test_rejects_invalid_pauses(db, clock):
    _, conn = db
    with pytest.raises(ValueError):
        make(conn, clock, min_pause=-1)
    with pytest.raises(ValueError):
        make(conn, clock, min_pause=5, max_pause=2)


@pytest.mark.asyncio
async def test_no_pause_unfollows_back_to_back_up_to_the_daily_limit(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig, daily_limit=3)
    for name in "abcd":
        worker.enqueue(name)
    for _ in range(3):
        assert await worker.step() == 0
    assert ig.calls == ["a", "b", "c"]
    assert worker.snapshot().pause_reason is PauseReason.DAILY_LIMIT


@pytest.mark.asyncio
async def test_daily_limit_wait_rechecks_the_clock_often(db, clock):
    """asyncio timers stall while the computer sleeps, so never wait until midnight in one go."""
    _, conn = db
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock.advance(seconds)
        await asyncio.sleep(0)

    ig = FakeInstagram()
    worker = Worker(conn, ig, w.Limits(daily_limit=1), clock=clock, sleep=fake_sleep, rng=random.Random(0))
    worker.enqueue("a")
    worker.enqueue("b")
    task = asyncio.create_task(worker.run())
    try:
        for _ in range(20_000):
            await asyncio.sleep(0)
            if ig.calls == ["a", "b"]:
                break
        assert ig.calls == ["a", "b"]  # "b" went out after midnight
        assert max(sleeps) <= w.RECHECK_SECONDS
    finally:
        task.cancel()


def test_enqueue_all_pauses_first_and_skips_accounts_already_queued(db, clock):
    _, conn = db
    worker = make(conn, clock)
    worker.enqueue("b")
    assert worker.enqueue_all(["a", "b", "c"]) == 2
    assert worker.pause_reason() is PauseReason.USER
    assert w.queued_usernames(conn) == ["b", "a", "c"]
    assert status(conn, "c")[0] == "queued"


@pytest.mark.asyncio
async def test_without_daily_limit_the_queue_never_waits_for_tomorrow(db, clock):
    _, conn = db
    ig = FakeInstagram()
    worker = make(conn, clock, ig, daily_limit=None)
    names = [f"u{i}" for i in range(500)]
    worker.enqueue_all(names)
    worker.resume()
    await drain(worker, clock, steps=600)
    assert ig.calls == names
    snap = worker.snapshot()
    assert snap.pause_reason is None and not snap.limit_reached
    assert snap.done_today == 500
