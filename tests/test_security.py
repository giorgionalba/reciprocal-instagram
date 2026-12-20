"""Only the app's own pages may drive it, and Disconnect forgets the Instagram session."""

import pytest
from fastapi.testclient import TestClient

from reciprocal import db
from reciprocal.instagram import InstagramSession
from reciprocal.main import create_app

BASE = "http://localhost:8000"


@pytest.fixture
def profile(tmp_path):
    folder = tmp_path / "browser-profile"
    folder.mkdir()
    (folder / "Local State").write_text("{}")
    (folder / "Cookies").write_text("session")
    return folder


@pytest.fixture
def app(tmp_path, profile):
    return create_app(tmp_path / "app.db", instagram=InstagramSession(profile))


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE)


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"Origin": "http://localhost:3000"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
])
@pytest.mark.parametrize("path", ["/queue/all", "/queue/resume", "/disconnect"])
def test_actions_from_other_sites_are_rejected(client, profile, headers, path):
    assert client.post(path, headers=headers).status_code == 403
    assert profile.exists()


def test_own_pages_and_local_tools_may_act(client):
    own = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}
    assert client.post("/queue/pause", headers=own).status_code == 200
    assert client.post("/queue/pause").status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000", "localhost.evil.example"])
def test_unknown_host_names_are_rejected(client, host):
    assert client.get("/setup", headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000"])
def test_local_host_names_are_accepted(client, host):
    assert client.get("/setup", headers={"Host": host}).status_code == 200


def test_disconnect_deletes_the_session_and_keeps_the_data(client, app, profile):
    app.state.runtime.connected_as = "me"
    assert 'hx-post="/disconnect"' in client.get("/setup").text
    response = client.post("/disconnect")
    assert response.status_code == 200 and response.headers["HX-Redirect"] == "/setup"
    assert not profile.exists()
    assert app.state.runtime.connected_as is None
    assert 'hx-post="/disconnect"' not in client.get("/setup").text


def test_disconnect_pauses_the_queue(client, app):
    client.post("/disconnect")
    assert app.state.runtime.worker.snapshot().paused


def test_disconnect_waits_for_a_running_action(client, app, profile):
    app.state.runtime.worker._processing = "someone"
    assert client.post("/disconnect").status_code == 409
    assert profile.exists()


def test_disconnect_never_deletes_a_folder_that_is_not_a_browser_profile(tmp_path):
    folder = tmp_path / "documents"
    folder.mkdir()
    (folder / "thesis.txt").write_text("keep me")
    app = create_app(tmp_path / "app.db", instagram=InstagramSession(folder))
    TestClient(app, base_url=BASE).post("/disconnect")
    assert (folder / "thesis.txt").exists()
