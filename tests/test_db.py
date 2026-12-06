from reciprocal import db


def add_account(conn, username, followed_since=None, in_current_export=1):
    conn.execute(
        "INSERT INTO accounts (username, followed_since, in_current_export, updated_at) VALUES (?, ?, ?, ?)",
        (username, followed_since, in_current_export, db.now()),
    )


def test_schema_has_all_spec_tables(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"accounts", "keep_list", "actions_log", "imports", "queue"} <= tables


def test_connect_is_idempotent(tmp_path):
    db.connect(tmp_path / "x.db").close()
    db.connect(tmp_path / "x.db").close()


def test_keep_list_hides_account_and_undo_restores_it(conn):
    add_account(conn, "ana")
    add_account(conn, "beto")
    db.add_to_keep_list(conn, "Ana")
    assert [r["username"] for r in db.non_followers(conn)] == ["beto"]
    assert [r["username"] for r in db.kept_accounts(conn)] == ["ana"]
    assert db.count_non_followers(conn) == 1 and db.count_kept(conn) == 1
    db.remove_from_keep_list(conn, "ana")
    assert db.count_non_followers(conn) == 2 and db.count_kept(conn) == 0


def test_search_is_case_insensitive_and_treats_wildcards_literally(conn):
    add_account(conn, "cafe_palermo")
    add_account(conn, "cafexpalermo")
    assert [r["username"] for r in db.non_followers(conn, query="CAFE_")] == ["cafe_palermo"]
    assert len(db.non_followers(conn, query="%")) == 0


def test_sorting(conn):
    add_account(conn, "b", followed_since=200)
    add_account(conn, "a", followed_since=100)
    add_account(conn, "c", followed_since=None)
    names = lambda sort: [r["username"] for r in db.non_followers(conn, sort=sort)]
    assert names("recent") == ["b", "a", "c"]
    assert names("oldest") == ["a", "b", "c"]
    assert names("name") == ["a", "b", "c"]
    assert names("bogus") == names("recent")


def test_accounts_out_of_current_export_are_hidden(conn):
    add_account(conn, "gone", in_current_export=0)
    assert db.non_followers(conn) == []


def test_unfollowed_today_counts_only_todays_successes(conn):
    rows = [
        ("a", "unfollow", db.DONE, db.now()),
        ("b", "unfollow", db.ERROR, db.now()),
        ("c", "unfollow", db.DONE, "2000-01-01T10:00:00"),
    ]
    conn.executemany("INSERT INTO actions_log (username, action, result, created_at) VALUES (?, ?, ?, ?)", rows)
    assert db.unfollowed_today(conn) == 1
