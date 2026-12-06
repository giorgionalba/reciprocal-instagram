"""Runtime settings shared by the app, the worker and the scanner."""

import os
from pathlib import Path

# Safety limits from the spec (section 3). Later stages read these too.
DAILY_UNFOLLOW_LIMIT: int | None = None  # None: no daily limit
MIN_PAUSE_SECONDS = 0
MAX_PAUSE_SECONDS = 0


def browser_profile() -> Path:
    """Persistent Chromium profile with the user's Instagram session. Git-ignored."""
    return Path(os.environ.get("RECIPROCAL_BROWSER_PROFILE", "browser-profile"))


def db_path() -> Path:
    """Location of the SQLite database. Git-ignored: it holds the user's data."""
    return Path(os.environ.get("RECIPROCAL_DB", "reciprocal.db"))
