import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reciprocal import db
from reciprocal.main import create_app, month_year, short_date, thousands

FIXTURES = Path(__file__).parent / "fixtures"
ZIP = FIXTURES / "instagram-tu_usuario-2026-12-02-AbCdEf.zip"
HX = {"HX-Request": "true"}


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "app.db"


@pytest.fixture
def client(db_path):
    return TestClient(create_app(db_path), base_url="http://localhost")


def upload_zip(client, headers=None):
    with open(ZIP, "rb") as fh:
        return client.post("/import", files=[("files", (ZIP.name, fh, "application/zip"))],
                           headers=headers or {}, follow_redirects=False)


def test_first_visit_goes_to_setup(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/setup"
    page = client.get("/setup").text
    assert '<html lang="en">' in page
    assert "See who doesn’t follow you back" in page
    assert 'disabled>Review accounts' in page


def test_upload_zip_with_htmx_shows_summary_and_enables_cta(client):
    response = upload_zip(client, HX)
    assert response.status_code == 200
    assert "Following 6 accounts with 3 followers." in response.text
    assert "Export from Dec 2, 2026" in response.text
    assert 'hx-swap-oob="true"' in response.text and 'href="/">Review accounts' in response.text


def test_upload_loose_json_files_without_htmx_redirects_to_list(client):
    files = [("files", (p.name, p.read_bytes(), "application/json"))
             for p in sorted((FIXTURES / "new_format").glob("*.json"))]
    response = client.post("/import", files=files, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/"


def test_bad_upload_shows_english_error(client):
    bad = [("files", ("following.json", json.dumps({"relationships_following": []}), "application/json"))]
    response = client.post("/import", files=bad, headers=HX)
    assert "Missing followers_1.json" in response.text and 'role="alert"' in response.text
    assert client.post("/import", files=bad).status_code == 400


def test_list_page_shows_counters_rows_and_profile_links(client):
    upload_zip(client)
    page = client.get("/").text
    assert "3 accounts don’t follow you back" in page
    assert "You follow 6 accounts." in page
    assert "Export from Dec 2, 2026" in page
    assert "<strong>0</strong> <span class=\"muted\">unfollowed</span>" in page
    assert "of None" not in page and 'class="bar"' not in page
    assert "0 queued" in page
    assert 'href="https://www.instagram.com/lucia.codes/"' in page
    assert f"Following since {month_year(1677628800)}" in page
    assert 'hx-post="/accounts/lucia.codes/unfollow"' in page


def test_search_and_sort(client):
    upload_zip(client)
    rows = client.get("/rows", params={"q": "CAFE"}).text
    assert "cafe.palermo" in rows and "lucia.codes" not in rows
    by_name = client.get("/rows", params={"sort": "name"}).text
    assert by_name.index("cafe.palermo") < by_name.index("lucia.codes") < by_name.index("solo.href")
    recent = client.get("/rows", params={"sort": "recent"}).text
    assert recent.index("solo.href") < recent.index("lucia.codes") < recent.index("cafe.palermo")
    assert "No accounts match" in client.get("/rows", params={"q": "zzz"}).text


def test_keep_and_undo_update_list_and_counters(client):
    upload_zip(client)
    response = client.post("/accounts/lucia.codes/keep", data={"tab": "pending", "q": "", "sort": "recent"}, headers=HX)
    assert "lucia.codes" not in response.text.split('id="remaining-title"')[0]
    assert "2 accounts don’t follow you back" in response.text
    assert "(1)" in response.text

    kept_tab = client.get("/?tab=kept").text
    assert "lucia.codes" in kept_tab and "Undo" in kept_tab

    response = client.post("/accounts/lucia.codes/unkeep", data={"tab": "kept"}, headers=HX)
    assert "Accounts you choose to keep following will appear here." in response.text
    assert "3 accounts don’t follow you back" in response.text


def test_keep_rejects_invalid_usernames(client):
    upload_zip(client)
    assert client.post("/accounts/bad name!/keep").status_code == 404


def test_keep_list_survives_reimport(client, db_path):
    upload_zip(client)
    client.post("/accounts/cafe.palermo/keep", data={"tab": "pending"})
    upload_zip(client)
    page = client.get("/").text
    assert "2 accounts don’t follow you back" in page
    assert "Kept <span id=\"kept-count\">(1)</span>" in page


def test_history_tab_lists_actions(client, db_path):
    upload_zip(client)
    conn = db.connect(db_path)
    with conn:
        conn.execute("INSERT INTO actions_log (username, action, result, created_at) VALUES "
                     "('viejo.amigo', 'unfollow', 'done', '2026-12-03T10:15:00')")
    conn.close()
    page = client.get("/?tab=history").text
    assert "viejo.amigo" in page and "Dec 3, 10:15" in page


def test_list_displays_saved_errors_in_english(client, db_path):
    upload_zip(client)
    with db.connect(db_path) as conn:
        conn.execute(
            "UPDATE accounts SET status = ?, last_error = ? WHERE username = ?",
            (db.ERROR, "Instagram revirtió el cambio.", "lucia.codes"),
        )

    page = client.get("/").text
    assert "Instagram reverted the change." in page
    assert "Instagram revirtió el cambio." not in page


def test_formatters():
    assert thousands(1204) == "1,204"
    assert short_date("2026-12-02") == "Dec 2, 2026"
    assert short_date("2026-12-04T14:30:00") == "Dec 4, 14:30"
    assert month_year(None) == ""
    assert month_year(1677628800).endswith("2023")
