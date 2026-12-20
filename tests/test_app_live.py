"""Queue, brakes, scan and connection routes with a fake Instagram session."""

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reciprocal.instagram import Result, Status
from reciprocal.main import create_app
from reciprocal.worker import Limits

ZIP = Path(__file__).parent / "fixtures" / "instagram-tu_usuario-2026-12-02-AbCdEf.zip"
FAST = Limits(daily_limit=50, min_pause=0.01, max_pause=0.02)


class FakeInstagram:
    """Stands in for InstagramSession: never opens a browser."""

    def __init__(self, outcome=Status.DONE):
        self.outcome = outcome
        self.unfollowed = []
        self.is_open = False
        self.username = None

    async def unfollow(self, username):
        self.unfollowed.append(username)
        return Result(self.outcome)

    async def open_login(self):
        self.is_open = True

    async def logged_in_username(self):
        return self.username

    async def scan(self, cancelled, progress, sleep):
        progress("following", 3, 3)
        progress("followers", 2, 3)
        return {"a", "b", "lucia.codes"}, {"a", "b"}

    async def close(self):
        pass


def upload(client):
    with open(ZIP, "rb") as fh:
        client.post("/import", files=[("files", (ZIP.name, fh, "application/zip"))])


def wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def fake():
    return FakeInstagram()


@pytest.fixture
def client(tmp_path, fake):
    with TestClient(create_app(tmp_path / "app.db", instagram=fake, limits=FAST), base_url="http://localhost") as client:
        upload(client)
        yield client


def test_unfollow_is_queued_instantly_then_done(client, fake):
    row = client.post("/accounts/lucia.codes/unfollow").text
    assert "Queued" in row or "Unfollowing" in row or "Unfollowed" in row
    assert wait_for(lambda: "Unfollowed" in client.get("/").text)
    assert fake.unfollowed == ["lucia.codes"]
    assert "<strong>1</strong>" in client.get("/live").text


def test_only_listed_pending_accounts_can_be_queued(client, fake):
    assert client.post("/accounts/someone.else/unfollow").status_code == 409
    client.post("/accounts/cafe.palermo/keep", data={})
    assert client.post("/accounts/cafe.palermo/unfollow").status_code == 409
    assert fake.unfollowed == []


def test_cancel_while_queued(client, fake):
    client.post("/queue/pause")
    client.post("/accounts/lucia.codes/unfollow")
    row = client.post("/accounts/lucia.codes/cancel").text
    assert "Unfollow" in row
    client.post("/queue/resume")
    time.sleep(0.1)
    assert fake.unfollowed == []


def test_block_shows_banner_and_resume(tmp_path):
    fake = FakeInstagram(Status.BLOCKED)
    with TestClient(create_app(tmp_path / "app.db", instagram=fake, limits=FAST), base_url="http://localhost") as client:
        upload(client)
        client.post("/accounts/lucia.codes/unfollow")
        assert wait_for(lambda: 'role="alert"' in client.get("/live").text)
        live = client.get("/live").text
        assert "Queue paused after Instagram asked you to try again later." in live
        assert "Resume" in live
        # The account stays queued, first in line.
        assert "Queued" in client.get("/").text
        assert "Pause" in client.post("/queue/resume").text


def test_scan_publishes_list_and_warns_about_missing_accounts(client):
    client.post("/scan")
    assert wait_for(lambda: "Done." in client.get("/scan").text)
    panel = client.get("/scan").text
    assert "Instagram did not show 1 follower" in panel
    page = client.get("/").text
    assert "Scanned on" in page and "1 account doesn’t follow you back" in page


def test_connect_opens_browser_and_shows_username(client, fake):
    assert "Complete sign-in in the Instagram window" in client.post("/connect").text
    assert wait_for(lambda: fake.is_open)
    fake.username = "tu_usuario"
    assert "Connected as @tu_usuario" in client.get("/connect").text


def test_live_poll_only_resends_rows_changed_since_the_last_one(client):
    client.post("/queue/pause")
    client.post("/accounts/lucia.codes/unfollow")
    assert 'id="row-lucia-codes"' in client.get("/live?since=2000-01-01T00:00:00").text
    unchanged = client.get("/live?since=2999-01-01T00:00:00").text
    assert 'id="row-lucia-codes"' not in unchanged
    assert 'hx-get="/live?since=' in unchanged


def test_row_ids_are_valid_css_selectors_for_dotted_usernames(client):
    """A dot in "#row-lucia.codes" reads as a class, so htmx found no target and the
    "Unfollow" button did nothing."""
    page = client.get("/").text
    assert 'id="row-lucia-codes"' in page
    assert 'hx-target="#row-lucia-codes"' in page
    assert "#row-lucia.codes" not in page


def test_enqueue_all_queues_the_list_paused_so_the_user_can_cancel(client, fake):
    client.post("/accounts/cafe.palermo/keep", data={})
    page = client.post("/queue/all", data={"tab": "pending", "q": "", "sort": "recent"}).text
    assert "Unfollow" not in page and "Queued" in page
    assert 'id="row-cafe-palermo"' not in page  # kept accounts are left alone
    assert "Resume" in client.get("/live").text
    time.sleep(0.1)
    assert fake.unfollowed == []
    client.post("/accounts/lucia.codes/cancel")
    client.post("/queue/resume")
    assert wait_for(lambda: "0 queued" in client.get("/live").text)
    assert "lucia.codes" not in fake.unfollowed and fake.unfollowed


def test_list_shows_enqueue_all_button(client):
    assert 'hx-post="/queue/all"' in client.get("/").text
