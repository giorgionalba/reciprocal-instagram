"""FastAPI app: routes, templates, the background worker and the ``app`` entry point.

Routes that touch the worker, the scanner or the browser are ``async def``: they share
one SQLite connection and one Instagram session that live on the event loop. Plain
list routes are sync and open their own connection per request.
"""

import asyncio
import contextlib
import re
import sqlite3
import threading
import webbrowser
import zlib
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from reciprocal import config, db, importer
from reciprocal.instagram import InstagramSession
from reciprocal.scanner import Scanner, ScanResult
from reciprocal.worker import Limits, PauseReason, Worker

PACKAGE_DIR = Path(__file__).parent
USERNAME = re.compile(r"^[a-z0-9._]{1,30}$")
TABS = ("pending", "kept", "history")
LOCAL_HOSTS = ("localhost", "127.0.0.1")

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
AVATAR_COLORS = ("#FDE2EC", "#FFE8D1", "#E6E0FA", "#DDEBFF", "#FFF2C7", "#DFF3E4")


# --- Formatting helpers ----------------------------------------


def month_year(ts: int | None) -> str:
    """Unix timestamp -> "Mar 2023"."""
    if not ts:
        return ""
    d = datetime.fromtimestamp(ts)
    return f"{MONTHS[d.month - 1]} {d.year}"


def short_date(value: str | None) -> str:
    """ISO date -> "Dec 2, 2026"; ISO datetime -> "Dec 4, 14:30"."""
    if not value:
        return ""
    if "T" in value:
        d = datetime.fromisoformat(value)
        return f"{MONTHS[d.month - 1]} {d.day}, {d:%H:%M}"
    d = date.fromisoformat(value)
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def thousands(n: int) -> str:
    """1204 -> "1,204"."""
    return f"{n:,}"


def initials(username: str) -> str:
    letters = re.sub(r"[^a-z]", "", username.lower())
    return (letters[:2] or username[:2]).upper()


def row_id(username: str) -> str:
    """HTML id for an account row, usable as a CSS selector: "lucia.codes" -> "row-lucia-codes".

    A dot would read as a class in "#row-lucia.codes". Usernames never contain "-", so
    the ids stay unique.
    """
    return "row-" + username.replace(".", "-")


def avatar_color(username: str) -> str:
    return AVATAR_COLORS[zlib.crc32(username.encode()) % len(AVATAR_COLORS)]


LEGACY_ACCOUNT_ERRORS = {
    "Usuario inválido.": "Invalid username.",
    "No se pudo comprobar el estado del perfil.": "Could not verify the profile status.",
    "Instagram abrió otro perfil.": "Instagram opened a different profile.",
    "Instagram revirtió el cambio.": "Instagram reverted the change.",
}


def account_error(message: str | None) -> str:
    """Display errors saved by previous versions in English."""
    if not message:
        return "Profile unavailable."
    if message.startswith("Error inesperado:"):
        return message.replace("Error inesperado:", "Unexpected error:", 1)
    return LEGACY_ACCOUNT_ERRORS.get(message, message)


def data_label(row: sqlite3.Row | None) -> str:
    if row is None:
        return ""
    if row["source"] == "scan":
        return f"Scanned on {short_date(row['data_date'])}"
    return f"Export from {short_date(row['data_date'])}"


# Banner copy for each reason the worker stopped by itself: (title, detail).
# "{queued}" is replaced with the number of accounts waiting.
BRAKE_COPY = {
    PauseReason.BLOCKED: (
        "Queue paused after Instagram asked you to try again later.",
        "Still queued: {queued:,}. Wait at least a few hours before resuming.",
    ),
    PauseReason.CHALLENGE: (
        "Queue paused for Instagram verification.",
        "Confirm your identity in the Instagram window before resuming.",
    ),
    PauseReason.LOGGED_OUT: (
        "Your Instagram session ended.",
        "Reconnect Instagram, then select Resume.",
    ),
    PauseReason.ERRORS: (
        "Queue paused after three consecutive errors.",
        "Check the Instagram window before resuming.",
    ),
}

SCAN_STOP_COPY = {
    "cancelled": "Scan canceled. Your previous list is still available.",
    "incomplete": "The scan was incomplete. Your previous list is still available.",
    "blocked": "Instagram asked you to try again later. The queue is paused and your previous list is still available.",
    "challenge": "Instagram requested verification. The queue is paused and your previous list is still available.",
    "logged_out": "Your Instagram session ended. Reconnect Instagram to scan again.",
    "daily_limit": "You’ve reached today’s limit of two scans. Try tomorrow or upload an export.",
    "busy": "A scan is already running.",
}


@dataclass
class Runtime:
    """Everything that lives on the event loop: one connection, browser, worker, scanner."""

    conn: sqlite3.Connection
    session: InstagramSession
    worker: Worker
    scanner: Scanner
    scan_task: asyncio.Task | None = None
    last_scan: ScanResult | None = None
    connected_as: str | None = None
    tasks: set[asyncio.Task] = field(default_factory=set)

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    @property
    def scanning(self) -> bool:
        return self.scan_task is not None and not self.scan_task.done()

    async def scan(self) -> None:
        """Run one scan with the queue on hold; a brake from the scan pauses the queue."""
        async with self.worker.paused_for_scan():
            result = await self.scanner.run()
        self.last_scan = result
        self.worker.brake(result.reason)


# --- Request guard ------------------------------------------------------------


def rejection(request: Request) -> int | None:
    """Status code for a request that did not come from this app, else None.

    Other websites open in the same browser can send requests to localhost. The Host
    check stops DNS rebinding; the origin checks stop cross-site actions. Tools such
    as curl send neither header and stay allowed.
    """
    host = request.headers.get("host", "")
    if urlsplit(f"//{host}").hostname not in LOCAL_HOSTS:
        return 400
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{host}":
        return 403
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return 403
    return None


# --- App ----------------------------------------------------------------------


def create_app(
    db_path: str | Path | None = None,
    instagram: InstagramSession | None = None,
    limits: Limits = Limits(
        daily_limit=config.DAILY_UNFOLLOW_LIMIT,
        min_pause=config.MIN_PAUSE_SECONDS,
        max_pause=config.MAX_PAUSE_SECONDS,
    ),
) -> FastAPI:
    db_path = db_path or config.db_path()
    loop_conn = db.connect(db_path)
    session = instagram or InstagramSession(config.browser_profile())
    runtime = Runtime(
        conn=loop_conn,
        session=session,
        worker=Worker(loop_conn, session, limits),
        scanner=Scanner(loop_conn, session),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        worker_task = asyncio.create_task(runtime.worker.run())
        try:
            yield
        finally:
            for task in (worker_task, runtime.scan_task, *runtime.tasks):
                if task:
                    task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)
            with contextlib.suppress(Exception):
                await session.close()
            loop_conn.close()

    app = FastAPI(title="Recíproco", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.runtime = runtime

    @app.middleware("http")
    async def only_own_requests(request: Request, call_next):
        if status := rejection(request):
            return Response(status_code=status)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
    templates.env.filters.update(
        month_year=month_year, short_date=short_date, thousands=thousands,
        initials=initials, avatar_color=avatar_color, row_id=row_id, account_error=account_error,
    )

    templates.env.globals["has_session"] = lambda: getattr(session, "has_session", False)

    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = db.connect(db_path)
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[sqlite3.Connection, Depends(get_conn)]

    def list_state(conn: sqlite3.Connection, tab: str, q: str, sort: str) -> dict:
        tab = tab if tab in TABS else "pending"
        sort = sort if sort in db.SORTS else "recent"
        if tab == "kept":
            rows = db.kept_accounts(conn, q, sort)
        elif tab == "history":
            rows = db.history(conn, q)
        else:
            rows = db.non_followers(conn, q, sort)
        return {
            "tab": tab, "q": q, "sort": sort, "rows": rows,
            "remaining": db.count_non_followers(conn),
            "kept_count": db.count_kept(conn),
        }

    def render_rows(request: Request, conn: sqlite3.Connection, tab: str, q: str, sort: str, oob: bool) -> HTMLResponse:
        context = list_state(conn, tab, q, sort) | {"oob": oob}
        return templates.TemplateResponse(request, "_rows.html", context)

    def live_state() -> dict:
        """Counters, pause state, brake banner and scan progress for the live panel."""
        snap = runtime.worker.snapshot()
        reason = snap.pause_reason
        banner = None
        if reason in BRAKE_COPY:
            title, detail = BRAKE_COPY[reason]
            banner = {"title": title, "detail": detail.format(queued=snap.queued)}
        polled_at = db.now()
        scan = runtime.scanner.progress if runtime.scanning else None
        last = runtime.last_scan
        return {
            "polled_at": polled_at,
            "snap": snap,
            "progress_line": snap.progress_line(),
            "banner": banner,
            "can_resume": snap.paused and reason is not PauseReason.SCAN,
            "scanning": runtime.scanning,
            "scan_progress": scan,
            "scan_message": (last.warning if last and last.reason == "complete"
                             else SCAN_STOP_COPY.get(last.reason) if last else None),
            "connected_as": runtime.connected_as,
        }

    def changed_rows(since: str | None) -> list[sqlite3.Row]:
        """Accounts to refresh out of band: the one in progress and those changed since the
        last poll. Resending the whole queue freezes the page once it holds hundreds.
        """
        since = since or (datetime.now() - timedelta(seconds=10)).isoformat(timespec="seconds")
        return runtime.conn.execute(
            """
            SELECT * FROM accounts
            WHERE in_current_export = 1
              AND username NOT IN (SELECT username FROM keep_list)
              AND (status = ? OR updated_at >= ?)
            """,
            (db.PROCESSING, since),
        ).fetchall()

    def render_live(request: Request) -> HTMLResponse:
        context = live_state() | {
            "rows": changed_rows(request.query_params.get("since")),
            "remaining": db.count_non_followers(runtime.conn),
        }
        return templates.TemplateResponse(request, "_live.html", context)

    def render_row(request: Request, username: str) -> HTMLResponse:
        account = runtime.conn.execute(
            "SELECT * FROM accounts WHERE username = ?", (username,)
        ).fetchone()
        if account is None:
            raise HTTPException(404)
        return templates.TemplateResponse(request, "_row.html", {"account": account, "oob": False})

    def check_username(username: str) -> str:
        username = username.lower()
        if not USERNAME.match(username):
            raise HTTPException(404)
        return username

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request, tab: str = "pending", q: str = "", sort: str = "recent"):
        conn = runtime.conn
        latest = db.latest_import(conn)
        if latest is None:
            return RedirectResponse("/setup", status_code=303)
        context = list_state(conn, tab, q, sort) | live_state() | {
            "data_label": data_label(latest),
            "following_count": latest["following_count"],
            "oob": False,
        }
        return templates.TemplateResponse(request, "list.html", context)

    # --- Queue (spec 6.4) ----------------------------------------------------

    @app.post("/accounts/{username}/unfollow", response_class=HTMLResponse)
    async def unfollow(request: Request, username: str):
        username = check_username(username)
        # Only accounts the user is looking at in "Not following back" can be queued.
        account = runtime.conn.execute(
            """
            SELECT status FROM accounts
            WHERE username = ? AND in_current_export = 1
              AND username NOT IN (SELECT username FROM keep_list)
            """,
            (username,),
        ).fetchone()
        if account is None or account["status"] != db.PENDING:
            raise HTTPException(409)
        runtime.worker.enqueue(username)
        return render_row(request, username)

    @app.post("/queue/all", response_class=HTMLResponse)
    async def enqueue_all(request: Request):
        """Queue the whole list, paused, so the user cancels the ones to keep and resumes."""
        form = await request.form()
        sort = str(form.get("sort", "recent"))
        runtime.worker.enqueue_all(db.queueable(runtime.conn, sort))
        return render_rows(request, runtime.conn, "pending", str(form.get("q", "")), sort, oob=True)

    @app.post("/accounts/{username}/cancel", response_class=HTMLResponse)
    async def cancel(request: Request, username: str):
        username = check_username(username)
        runtime.worker.cancel(username)
        return render_row(request, username)

    @app.post("/queue/pause", response_class=HTMLResponse)
    async def pause(request: Request):
        runtime.worker.pause()
        return render_live(request)

    @app.post("/queue/resume", response_class=HTMLResponse)
    async def resume(request: Request):
        runtime.worker.resume()
        return render_live(request)

    @app.get("/live", response_class=HTMLResponse)
    async def live(request: Request):
        return render_live(request)

    # --- Instagram connection (spec 5.2) --------------------------------------

    @app.post("/connect", response_class=HTMLResponse)
    async def connect(request: Request):
        """Open the visible browser on instagram.com; the user logs in by hand there."""
        runtime.spawn(session.open_login())
        return templates.TemplateResponse(request, "_connect.html", {"waiting": True, "connected_as": None})

    @app.get("/connect", response_class=HTMLResponse)
    async def connect_status(request: Request):
        if session.is_open:
            with contextlib.suppress(Exception):
                runtime.connected_as = await session.logged_in_username()
        return templates.TemplateResponse(
            request, "_connect.html",
            {"waiting": session.is_open and not runtime.connected_as, "connected_as": runtime.connected_as},
        )

    @app.post("/disconnect")
    async def disconnect():
        """Sign out on this computer. Lists and history stay."""
        if runtime.scanning or runtime.worker.snapshot().processing:
            raise HTTPException(409)
        runtime.worker.pause()
        await session.disconnect()
        runtime.connected_as = None
        return Response(headers={"HX-Redirect": "/setup"})

    # --- Scan (spec 6.2) ------------------------------------------------------

    @app.post("/scan", response_class=HTMLResponse)
    async def start_scan(request: Request):
        if not runtime.scanning:
            runtime.last_scan = None
            runtime.scan_task = runtime.spawn(runtime.scan())
        return render_scan(request)

    @app.post("/scan/cancel", response_class=HTMLResponse)
    async def cancel_scan(request: Request):
        runtime.scanner.cancel()
        return render_scan(request)

    @app.get("/scan", response_class=HTMLResponse)
    async def scan_status(request: Request):
        return render_scan(request)

    def render_scan(request: Request) -> HTMLResponse:
        context = live_state() | {
            "has_data": db.latest_import(runtime.conn) is not None,
            "complete": bool(runtime.last_scan and runtime.last_scan.reason == "complete"),
        }
        return templates.TemplateResponse(request, "_scan.html", context)

    @app.get("/rows", response_class=HTMLResponse)
    def rows(request: Request, conn: Conn, tab: str = "pending", q: str = "", sort: str = "recent"):
        return render_rows(request, conn, tab, q, sort, oob=False)

    @app.post("/accounts/{username}/keep", response_class=HTMLResponse)
    async def keep(request: Request, username: str, conn: Conn):
        db.add_to_keep_list(conn, check_username(username))
        form = await request.form()
        return render_rows(request, conn, str(form.get("tab", "pending")), str(form.get("q", "")),
                           str(form.get("sort", "recent")), oob=True)

    @app.post("/accounts/{username}/unkeep", response_class=HTMLResponse)
    async def unkeep(request: Request, username: str, conn: Conn):
        db.remove_from_keep_list(conn, check_username(username))
        form = await request.form()
        return render_rows(request, conn, str(form.get("tab", "kept")), str(form.get("q", "")),
                           str(form.get("sort", "recent")), oob=True)

    @app.get("/setup", response_class=HTMLResponse)
    async def setup(request: Request):
        latest = db.latest_import(runtime.conn)
        context = live_state() | {"has_data": latest is not None, "error": None, "complete": False}
        return templates.TemplateResponse(request, "setup.html", context)

    @app.post("/import", response_class=HTMLResponse)
    def upload(request: Request, conn: Conn, files: Annotated[list[UploadFile], File()]) -> Response:
        is_htmx = request.headers.get("HX-Request") == "true"
        try:
            result = importer.import_files(conn, [(f.filename or "", f.file) for f in files])
        except importer.ExportError as exc:
            if is_htmx:
                return templates.TemplateResponse(request, "_import_result.html", {"error": str(exc)})
            has_data = db.latest_import(conn) is not None
            return templates.TemplateResponse(
                request, "setup.html", {"has_data": has_data, "error": str(exc)}, status_code=400
            )
        if not is_htmx:
            return RedirectResponse("/", status_code=303)
        return templates.TemplateResponse(
            request, "_import_result.html",
            {"error": None, "result": result, "data_label": data_label(db.latest_import(conn))},
        )

    return app


app = create_app()


def run() -> None:
    """Entry point for ``uv run app``: serve on localhost and open the browser."""
    import uvicorn

    url = "http://localhost:8000"
    threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(app, host="127.0.0.1", port=8000)
