import sqlite3
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from reciprocal import instagram
from reciprocal.instagram import InstagramSession, ScanStopped, Status
from reciprocal.scanner import Progress, Scanner


class Dialog:
    def __init__(self, page):
        self.page = page

    async def wait_for(self, **kwargs):
        pass

    async def evaluate(self, script):
        if script == instagram.DIALOG_ROWS:
            return self.page.dom
        self.page.advance()


class Page:
    """Deliver recorded response events exactly when the dialog opens or scrolls."""

    def __init__(self, batches):
        self.batches = iter(batches)
        self.dom = []
        self.brake = None
        self.keyboard = AsyncMock()
        self.listener = None

    def on(self, event, listener):
        assert event == "response"
        self.listener = listener

    def remove_listener(self, event, listener):
        assert self.listener is listener
        self.listener = None

    def locator(self, selector):
        assert selector == instagram.DIALOG
        return Dialog(self)

    def advance(self):
        response, self.dom, self.brake = next(self.batches, (None, [], None))
        if response:
            self.listener(SimpleNamespace(
                url="https://www.instagram.com/api/v1/friendships/123/following/",
                status=200, json=AsyncMock(return_value=response),
            ))

    async def click(self, **kwargs):
        self.advance()


@pytest.mark.asyncio
@pytest.mark.parametrize("use_json", [True, False])
async def test_dialog_pages(monkeypatch, use_json):
    batches = [
        ({"users": [{"username": name}]} if use_json else None,
         ["irrelevant"] if use_json else [name.lower()], None)
        for name in ("Alpha", "Beta")
    ]
    page = Page(batches)
    monkeypatch.setattr(instagram, "safety_brake", AsyncMock(return_value=None))
    progress, sleep = Mock(), AsyncMock()
    result = await InstagramSession()._read_dialog(
        page, "following", page, 2, lambda: False, progress, sleep
    )
    assert result == {"alpha", "beta"}
    progress.assert_called_with("following", 2, 2)
    assert 2 <= sleep.await_args.args[0] <= 5
    assert page.listener is None


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE accounts(username TEXT PRIMARY KEY, followed_since INTEGER,
          in_current_export INTEGER, updated_at TEXT, status TEXT DEFAULT 'pending');
        CREATE TABLE imports(id INTEGER PRIMARY KEY, source TEXT, data_date TEXT,
          imported_at TEXT, following_count INTEGER, followers_count INTEGER,
          non_followers_count INTEGER, complete INTEGER);
        INSERT INTO accounts VALUES('old', 123, 1, '', 'queued'), ('gone', NULL, 1, '', 'pending');
    """)
    yield conn
    conn.close()


@pytest.mark.asyncio
async def test_publish_and_daily_limit(db):
    now = Mock(return_value=datetime(2026, 12, 4, 23, 50))
    session = AsyncMock()
    session.scan.return_value = ({"new", "old", "mutual"}, {"mutual"})
    scanner = Scanner(db, session, clock=now)
    assert (await scanner.run()).reason == "complete"
    assert db.execute("SELECT username, followed_since, status FROM accounts WHERE in_current_export=1 "
                      "ORDER BY username").fetchall() == [
        ("new", None, "pending"), ("old", 123, "queued")
    ]
    assert db.execute("SELECT source, following_count, followers_count, non_followers_count, complete "
                      "FROM imports").fetchone() == ("scan", 3, 1, 2, 1)
    await scanner.run()
    assert (await scanner.run()).reason == "daily_limit"
    assert session.scan.await_count == 2
    now.return_value = datetime(2026, 12, 5)
    assert (await scanner.run()).reason == "complete"


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["cancelled", "blocked", "logged_out", "incomplete"])
async def test_partial_scan_preserves_snapshot(db, monkeypatch, reason):
    async def brake(page):
        return page.brake

    monkeypatch.setattr(instagram, "safety_brake", brake)
    page = Page([(None, ["partial"], None),
                 (None, [], Status(reason) if reason in {"logged_out", "blocked"} else None)])
    session = InstagramSession()
    hook = AsyncMock()
    async def sleep(delay):
        if reason == "cancelled":
            scanner.cancel()

    async def scan(cancelled, progress, sleep):
        # 1 of 10 read: far beyond the tolerance, so the list never counts as finished.
        await session._read_dialog(page, "following", page, 10, cancelled, progress, sleep)
        pytest.fail("partial dialog returned")

    monkeypatch.setattr(session, "scan", scan)
    scanner = Scanner(db, session, hook, sleep=sleep)
    snapshot = db.execute("SELECT * FROM accounts").fetchall()
    assert (await scanner.run()).reason == reason
    assert db.execute("SELECT * FROM accounts").fetchall() == snapshot
    assert db.execute("SELECT complete FROM imports").fetchall() == [(0,)]
    assert [c.args for c in hook.await_args_list] == [(True, None), (False, reason)]
    assert page.listener is None
    assert not scanner.running


def test_exact_profile_counts():
    assert instagram.profile_count("1.204 seguidos") == 1204
    assert instagram.profile_count("1,204 followers") == 1204
    assert Progress("following", 420, 1204).message == "Reading following: 420 of 1,204"
    with pytest.raises(ScanStopped):
        instagram.profile_count("1.2K followers")


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["Perfil", "Profile"])
async def test_own_profile_to_publication(db, monkeypatch, label):
    from playwright.async_api import async_playwright

    profile = """
        <main><header>
          <a href="/mine/following/">2 following</a>
          <a href="/mine/followers/">1 followers</a>
        </header></main>
        <dialog><section role="dialog"></section></dialog>
        <script>
          for (const link of document.querySelectorAll('header a')) {
            link.onclick = event => {
              event.preventDefault();
              const names = link.pathname.includes('/following/') ? ['only', 'mutual'] : ['mutual'];
              const rows = names.map(name => '<a href="/' + name + '/">' + name + '</a>');
              document.querySelector('section').innerHTML = rows.join('');
              document.querySelector('dialog').showModal();
            }
          }
        </script>
    """
    async with async_playwright() as driver:
        browser = await driver.chromium.launch()
        page = await browser.new_page()

        async def serve(route):
            html = profile if route.request.url.endswith("/mine/") else f'<a href="/mine/">{label}</a>'
            await route.fulfill(content_type="text/html", body=html)

        await page.route("**/*", serve)
        session = InstagramSession()
        monkeypatch.setattr(session, "_browser_page", AsyncMock(return_value=page))
        scanner = Scanner(db, session)
        result = await scanner.run()
        assert result.following == {"only", "mutual"}
        assert result.followers == {"mutual"}
        assert scanner.progress.message == "Reading followers: 1 of 1"
        await browser.close()


@pytest.mark.asyncio
async def test_small_gap_is_accepted_when_list_stops_growing(monkeypatch):
    # The counter says 5 but Instagram only ever shows 3 (e.g. deactivated accounts).
    page = Page([(None, ["a", "b", "c"], None)])
    monkeypatch.setattr(instagram, "safety_brake", AsyncMock(return_value=None))
    progress = Mock()
    result = await InstagramSession()._read_dialog(
        page, "followers", page, 5, lambda: False, progress, AsyncMock()
    )
    assert result == {"a", "b", "c"}
    progress.assert_called_with("followers", 3, 5)


def test_scan_tolerance():
    assert instagram.scan_tolerance(0) == 2
    assert instagram.scan_tolerance(150) == 2
    assert instagram.scan_tolerance(1204) == 13


def test_scan_warning_names_missing_accounts():
    from reciprocal.scanner import ScanResult

    assert ScanResult("complete").warning is None
    assert ScanResult("complete", missing=(("following", 0), ("followers", 2))).warning == (
        "Instagram did not show 2 followers"
    )
    assert ScanResult("complete", missing=(("followers", 1),)).warning == (
        "Instagram did not show 1 follower"
    )
