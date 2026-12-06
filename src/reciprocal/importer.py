"""Parse Instagram's "Download your information" export and store the list (spec 6.1).

Accepts the full ``.zip`` or the loose ``followers_1.json`` (``followers_2.json``...) and
``following.json`` files. Instagram has changed the JSON shape over time, so the parser
is lenient: the username may be in ``string_list_data[].value``, in ``title`` or only in
the profile ``href``; the entries may be a bare list or wrapped in a
``relationships_*`` object.
"""

from __future__ import annotations

import json
import re
import sqlite3
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import PurePosixPath
from typing import BinaryIO, Iterable

from reciprocal import db

# Browsers add " (1)" to repeated downloads, so tolerate that suffix.
FOLLOWERS_NAME = re.compile(r"^followers(_\d+)?( \(\d+\))?\.json$", re.IGNORECASE)
FOLLOWING_NAME = re.compile(r"^following( \(\d+\))?\.json$", re.IGNORECASE)
# Instagram names the archive like "instagram-<user>-2026-12-02-AbCdEf.zip".
ZIP_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
PROFILE_HREF = re.compile(r"instagram\.com/(?:_u/)?([A-Za-z0-9._]+)/?")


class ExportError(ValueError):
    """The uploaded files can't be read as an export. The message is shown to the user."""


@dataclass
class ExportData:
    following: dict[str, int | None] = field(default_factory=dict)  # username -> followed since
    followers: set[str] = field(default_factory=set)
    data_date: date | None = None
    has_following: bool = False
    has_followers: bool = False

    def non_followers(self) -> dict[str, int | None]:
        """Accounts you follow that don't follow you back (usernames are lowercase)."""
        return {u: ts for u, ts in self.following.items() if u not in self.followers}


@dataclass
class ImportResult:
    following_count: int
    followers_count: int
    non_followers_count: int
    data_date: date


# --- Parsing -----------------------------------------------------------------


def _entries(payload: object) -> list[dict]:
    """Return the list of relationship entries, whatever the wrapper."""
    if isinstance(payload, list):
        return [e for e in payload if isinstance(e, dict)]
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key.startswith("relationships_") and isinstance(value, list):
                return [e for e in value if isinstance(e, dict)]
    raise ExportError("The file does not match Instagram’s export format.")


def _entry_user(entry: dict) -> tuple[str | None, int | None]:
    """Extract (lowercase username, timestamp) from one relationship entry."""
    username = None
    timestamp = None
    for item in entry.get("string_list_data") or []:
        if not isinstance(item, dict):
            continue
        if timestamp is None and isinstance(item.get("timestamp"), int) and item["timestamp"] > 0:
            timestamp = item["timestamp"]
        if not username and isinstance(item.get("value"), str) and item["value"].strip():
            username = item["value"]
        if not username and isinstance(item.get("href"), str):
            match = PROFILE_HREF.search(item["href"])
            if match:
                username = match.group(1)
    title = entry.get("title")
    if isinstance(title, str) and title.strip():
        # In newer exports the title holds the username and "value" is missing.
        username = username or title
    if not username:
        return None, timestamp
    return username.strip().lstrip("@").lower(), timestamp


def _load_json(raw: bytes, name: str) -> object:
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExportError(f"Could not read {name} because it is not valid JSON.") from exc


def _add_file(data: ExportData, name: str, raw: bytes) -> bool:
    """Parse one JSON file into ``data``. Returns False if the name isn't relevant."""
    base = PurePosixPath(name.replace("\\", "/")).name
    if FOLLOWING_NAME.match(base):
        data.has_following = True
        for entry in _entries(_load_json(raw, base)):
            username, ts = _entry_user(entry)
            if username:
                previous = data.following.get(username)
                data.following[username] = previous if previous is not None else ts
        return True
    if FOLLOWERS_NAME.match(base):
        data.has_followers = True
        for entry in _entries(_load_json(raw, base)):
            username, _ = _entry_user(entry)
            if username:
                data.followers.add(username)
        return True
    return False


def _date_from_name(name: str) -> date | None:
    for match in ZIP_DATE.finditer(name):
        try:
            return date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            continue
    return None


def _add_zip(data: ExportData, name: str, fileobj: BinaryIO) -> None:
    try:
        archive = zipfile.ZipFile(fileobj)
    except zipfile.BadZipFile as exc:
        raise ExportError(f"Could not open {name} because the ZIP file is damaged.") from exc
    with archive:
        found_date = None
        for info in archive.infolist():
            if info.is_dir() or not info.filename.lower().endswith(".json"):
                continue
            if _add_file(data, info.filename, archive.read(info)) and found_date is None:
                try:
                    found_date = datetime(*info.date_time).date()
                except ValueError:
                    pass
        data.data_date = data.data_date or _date_from_name(name) or found_date


def parse_files(files: Iterable[tuple[str, BinaryIO]]) -> ExportData:
    """Parse uploaded files: any mix of export ``.zip`` archives and loose JSON files."""
    data = ExportData()
    for name, fileobj in files:
        if name.lower().endswith(".zip"):
            _add_zip(data, name, fileobj)
        elif name.lower().endswith(".json"):
            _add_file(data, name, fileobj.read())
    if not data.has_following and not data.has_followers:
        raise ExportError(
            "Could not find followers_1.json or following.json. "
            "Upload the Instagram JSON export ZIP or the individual JSON files."
        )
    if not data.has_following:
        raise ExportError("Missing following.json (the accounts you follow).")
    if not data.has_followers:
        raise ExportError("Missing followers_1.json (your followers).")
    return data


def parse_paths(paths: Iterable[str]) -> ExportData:
    """Convenience wrapper over :func:`parse_files` for files on disk."""
    opened = []
    try:
        for path in paths:
            opened.append((str(path), open(path, "rb")))
        return parse_files(opened)
    finally:
        for _, fh in opened:
            fh.close()


# --- Storing -----------------------------------------------------------------


def store(conn: sqlite3.Connection, data: ExportData, source: str = "export") -> ImportResult:
    """Replace the current list with ``data``.

    The keep list, the actions log and each account's status are preserved: accounts
    missing from the new data are only flagged as ``in_current_export = 0``.
    """
    stamp = db.now()
    data_date = data.data_date or date.today()
    non_followers = data.non_followers()
    with conn:
        conn.execute("UPDATE accounts SET in_current_export = 0")
        conn.executemany(
            """
            INSERT INTO accounts (username, followed_since, in_current_export, updated_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT (username) DO UPDATE SET
                followed_since = COALESCE(excluded.followed_since, accounts.followed_since),
                in_current_export = 1,
                updated_at = excluded.updated_at
            """,
            [(u, ts, stamp) for u, ts in non_followers.items()],
        )
        conn.execute(
            """
            INSERT INTO imports (source, data_date, imported_at, following_count,
                                 followers_count, non_followers_count, complete)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            (source, data_date.isoformat(), stamp, len(data.following), len(data.followers), len(non_followers)),
        )
    return ImportResult(len(data.following), len(data.followers), len(non_followers), data_date)


def import_files(conn: sqlite3.Connection, files: Iterable[tuple[str, BinaryIO]]) -> ImportResult:
    return store(conn, parse_files(files))


__all__ = ["ExportData", "ExportError", "ImportResult", "import_files", "parse_files", "parse_paths", "store"]
