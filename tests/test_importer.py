import io
import json
import zipfile
from datetime import date
from pathlib import Path

import pytest

from reciprocal import db, importer
from reciprocal.importer import ExportError

FIXTURES = Path(__file__).parent / "fixtures"
NEW = FIXTURES / "new_format"
OLD = FIXTURES / "old_format"
ZIP = FIXTURES / "instagram-tu_usuario-2026-12-02-AbCdEf.zip"
NEW_FILES = [NEW / "followers_1.json", NEW / "followers_2.json", NEW / "following.json"]
NEW_NON_FOLLOWERS = {"lucia.codes", "cafe.palermo", "solo.href"}


def as_upload(name, payload):
    return (name, io.BytesIO(json.dumps(payload).encode()))


def following(*names):
    return {"relationships_following": [{"title": n, "string_list_data": [{"timestamp": 1}]} for n in names]}


def followers(*names):
    return [{"title": "", "string_list_data": [{"value": n, "timestamp": 1}]} for n in names]


# --- Parsing -----------------------------------------------------------------


def test_new_format_loose_files_with_multiple_followers_files():
    data = importer.parse_paths(NEW_FILES)
    assert data.followers == {"ana.fotos", "beto_run", "carla.dev"}
    assert len(data.following) == 6
    assert set(data.non_followers()) == NEW_NON_FOLLOWERS


def test_username_in_title_value_or_href():
    data = importer.parse_paths(NEW_FILES)
    assert "lucia.codes" in data.following  # from title, lowercased
    assert "solo.href" in data.following  # only in href


def test_followed_since_comes_from_following_timestamp():
    data = importer.parse_paths(NEW_FILES)
    assert data.non_followers()["lucia.codes"] == 1677628800


def test_old_format_with_value_and_wrapped_followers():
    data = importer.parse_paths([OLD / "followers_1.json", OLD / "following.json"])
    assert data.followers == {"ana.fotos"}
    assert data.non_followers() == {"martin_corre": 1667260800}


def test_usernames_are_compared_lowercase():
    data = importer.parse_files([as_upload("following.json", following("Mixed.Case", "other")),
                                 as_upload("followers_1.json", followers("mixed.case"))])
    assert set(data.non_followers()) == {"other"}


def test_zip_export_ignores_unrelated_files_and_reads_date_from_name():
    with open(ZIP, "rb") as fh:
        data = importer.parse_files([(ZIP.name, fh)])
    assert set(data.non_followers()) == NEW_NON_FOLLOWERS
    assert "python" not in data.following  # following_hashtags.json is not following.json
    assert data.data_date == date(2026, 12, 2)


def test_zip_without_date_in_name_uses_entry_date():
    with open(ZIP, "rb") as fh:
        data = importer.parse_files([("export.zip", fh)])
    assert data.data_date == date(2026, 12, 1)


def test_loose_files_have_no_data_date():
    assert importer.parse_paths(NEW_FILES).data_date is None


def test_browser_duplicate_suffix_is_accepted():
    data = importer.parse_files([as_upload("following (1).json", following("x")),
                                 as_upload("followers_1 (1).json", followers())])
    assert set(data.non_followers()) == {"x"}


@pytest.mark.parametrize(
    "files, message",
    [
        ([as_upload("following.json", following("a"))], "Missing followers_1.json"),
        ([as_upload("followers_1.json", followers("a"))], "Missing following.json"),
        ([as_upload("notes.json", {})], "Could not find"),
        ([("following.json", io.BytesIO(b"<html>")), as_upload("followers_1.json", [])], "not valid JSON"),
        ([as_upload("following.json", {"something": 1}), as_upload("followers_1.json", [])], "export format"),
        ([("export.zip", io.BytesIO(b"not a zip"))], "damaged"),
    ],
)
def test_invalid_uploads_raise_a_readable_error(files, message):
    with pytest.raises(ExportError, match=message):
        importer.parse_files(files)


def test_empty_zip_is_rejected():
    buf = io.BytesIO()
    zipfile.ZipFile(buf, "w").close()
    buf.seek(0)
    with pytest.raises(ExportError, match="Could not find"):
        importer.parse_files([("export.zip", buf)])


# --- Storing -----------------------------------------------------------------


def listed(conn):
    return {r["username"] for r in db.non_followers(conn)}


def test_store_builds_the_list_and_records_the_import(conn):
    result = importer.store(conn, importer.parse_paths(NEW_FILES))
    assert (result.following_count, result.followers_count, result.non_followers_count) == (6, 3, 3)
    assert listed(conn) == NEW_NON_FOLLOWERS
    row = db.latest_import(conn)
    assert row["source"] == "export" and row["complete"] == 1
    assert row["data_date"] == date.today().isoformat()  # loose files: import day
    assert row["following_count"] == 6


def test_store_records_export_date_from_zip(conn):
    with open(ZIP, "rb") as fh:
        importer.import_files(conn, [(ZIP.name, fh)])
    assert db.latest_import(conn)["data_date"] == "2026-12-02"


def test_reimport_keeps_keep_list_history_and_status(conn):
    importer.store(conn, importer.parse_files([as_upload("following.json", following("a", "b", "c")),
                                               as_upload("followers_1.json", followers())]))
    db.add_to_keep_list(conn, "b")
    conn.execute("UPDATE accounts SET status = ? WHERE username = 'c'", (db.ERROR,))
    conn.execute("INSERT INTO actions_log (username, action, result, created_at) VALUES ('x', 'unfollow', 'done', ?)",
                 (db.now(),))
    conn.commit()

    # New export: "a" followed back, "d" is new, "b" and "c" still don't follow back.
    importer.store(conn, importer.parse_files([as_upload("following.json", following("a", "b", "c", "d")),
                                               as_upload("followers_1.json", followers("a"))]))

    assert listed(conn) == {"c", "d"}
    assert [r["username"] for r in db.kept_accounts(conn)] == ["b"]
    assert db.history(conn)[0]["username"] == "x"
    status = conn.execute("SELECT status FROM accounts WHERE username = 'c'").fetchone()[0]
    assert status == db.ERROR
    assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 2


def test_kept_account_stays_kept_even_if_it_leaves_and_returns(conn):
    upload = lambda *names: importer.parse_files([as_upload("following.json", following(*names)),
                                                  as_upload("followers_1.json", followers())])
    importer.store(conn, upload("a"))
    db.add_to_keep_list(conn, "a")
    importer.store(conn, upload())
    importer.store(conn, upload("a"))
    assert listed(conn) == set()
    assert db.count_kept(conn) == 1


def test_reimport_without_timestamp_keeps_previous_followed_since(conn):
    importer.store(conn, importer.parse_paths(NEW_FILES))
    no_ts = {"relationships_following": [{"title": "lucia.codes", "string_list_data": []}]}
    importer.store(conn, importer.parse_files([as_upload("following.json", no_ts),
                                               as_upload("followers_1.json", [])]))
    row = conn.execute("SELECT followed_since FROM accounts WHERE username = 'lucia.codes'").fetchone()
    assert row[0] == 1677628800
