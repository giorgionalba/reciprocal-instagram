"""Visible, persistent Instagram browser for a single local user."""

import asyncio
import random
import re
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import (
    BrowserContext,
    Error,
    Page,
    Playwright,
    TimeoutError,
    async_playwright,
)

# Instagram URLs, selectors and localized UI strings.
HOME = "https://www.instagram.com"
PROFILE_HEADER = "main header"
BUTTON = "button"
# Button names may carry extra icon labels (e.g. "Following Down chevron icon"),
# so match the leading words only.
FOLLOW = re.compile(r"^(?:Follow|Seguir)(?:\s+(?:Back|también))?(?:\s|$)", re.I)
FOLLOWING = re.compile(r"^(?:Following|Siguiendo)(?:\s|$)", re.I)
REQUESTED = re.compile(r"^(?:Requested|Solicitado)(?:\s|$)", re.I)
UNFOLLOW = re.compile(r"^(Unfollow|Dejar de seguir)$", re.I)
BLOCK = re.compile(r"^(?:Try again later|Intent[áa] más tarde|Int[ée]ntalo (?:de nuevo )?más tarde|Vuelve a intentarlo más tarde|Action blocked|Acción bloqueada)[.!]?$", re.I)
CHALLENGE = re.compile(r"^(?:Confirm (?:your identity|it's you)|Confirm[áa] tu identidad|Enter (?:the )?security code|Ingres[áa] el código de seguridad)[.!]?$", re.I)
MISSING = re.compile(r"^(?:Sorry, this page isn't available|This page isn't available|Esta página no está disponible|Esta página no se encuentra disponible|Lo sentimos, esta página no está disponible)[.!]?$", re.I)
LOGIN_FORM = 'input[autocomplete="username"], input[name="username"]'
SIGNED_IN = 'a[href^="/direct/inbox"]'
CHALLENGE_PATH = re.compile(r"^/(?:challenge|checkpoint|accounts/(?:confirm_email|login/two_factor_verification|suspended|onetap/verification))(?:/|$)")
LOGIN_PATH = "/accounts/login"
# Instagram may flip the button to "Follow" before showing a block notice and
# flipping it back, so wait this long before trusting the new state.
SETTLE_MS = 2_500

PROFILE_LINK = re.compile(r"^(?:Profile|Perfil)$", re.I)
PROFILE_IMAGE = re.compile(r"(?:your profile picture|tu foto de perfil)", re.I)
RELATIONS = ("following", "followers")
COUNTER_TITLE = "[title]"
DIALOG = '[role="dialog"]'
USER_PATH = re.compile(r"/([a-zA-Z0-9._]{1,30})/?")
LIST_PATH = re.compile(r"/api/v1/friendships/(\d+)/(following|followers)/?")
# Traverse only profile links inside the scroll area. Suggestions are a separate list.
DIALOG_ROWS = r"""root => {
    const names = [];
    for (const node of root.querySelectorAll('a[href], h1, h2, h3, [role=heading], span')) {
        if (/^(suggested for you|suggestions for you|sugerencias para vos|sugerencias para ti)$/i
            .test(node.textContent.trim())) break;
        if (node.matches('a[href]')) {
            const url = new URL(node.href);
            if (url.origin === location.origin && /^\/([A-Za-z0-9._]{1,30})\/?$/.test(url.pathname))
                names.push(url.pathname.split('/')[1].toLowerCase());
        }
    }
    return names;
}"""
SCROLL_DIALOG = """root => {
    const area = [root, ...root.querySelectorAll('*')].find(el =>
        /auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight);
    if (area) area.scrollBy(0, area.clientHeight);
}"""


class Status(StrEnum):
    DONE = "done"
    ALREADY_NOT_FOLLOWING = "already_not_following"
    NOT_FOUND = "not_found"
    BLOCKED = "blocked"
    CHALLENGE = "challenge"
    LOGGED_OUT = "logged_out"
    ERROR = "error"


@dataclass(frozen=True)
class Result:
    status: Status
    message: str = ""


async def safety_brake(page: Page) -> Status | None:
    path = urlsplit(page.url).path
    if CHALLENGE_PATH.match(path) or await page.get_by_text(CHALLENGE).first.is_visible():
        return Status.CHALLENGE
    if await page.get_by_text(BLOCK).first.is_visible():
        return Status.BLOCKED
    if path.startswith(LOGIN_PATH) or await page.locator(LOGIN_FORM).first.is_visible():
        return Status.LOGGED_OUT
    return None


def scan_tolerance(total: int) -> int:
    """How many accounts a finished list may differ from the profile counter.

    Deactivated or restricted accounts count on the profile but never show up in the
    dialog, so an exact match rarely happens on real accounts.
    """
    return max(2, -(-total // 100))  # 1%, rounded up, at least 2


class ScanStopped(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def scan_checkpoint(page, cancelled):
    if brake := await safety_brake(page):
        raise ScanStopped(brake.value)
    if cancelled():
        raise ScanStopped("cancelled")


def profile_count(value):
    match = re.search(r"(?<![\w.,])([0-9]+(?:[.,\s][0-9]{3})*)(?![\w.,]|\s*(?:mil|million|millón|[km])\b)", value, re.I)
    if not match:
        raise ScanStopped("incomplete")
    return int(re.sub(r"\D", "", match[1]))


class InstagramSession:
    def __init__(self, profile: Path | str = "browser-profile"):
        self.profile = Path(profile)
        self._driver: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._lock = asyncio.Lock()

    async def _browser_page(self) -> Page:
        if self._context is None:
            if self._driver is None:
                self._driver = await async_playwright().start()
            try:
                context = await self._driver.chromium.launch_persistent_context(
                    self.profile, headless=False
                )
            except BaseException:
                await self._driver.stop()
                self._driver = None
                raise
            # The user may close the visible window; relaunch on the next call.
            context.on("close", lambda _: self._forget_context(context))
            self._context = context
        if self._page is None or self._page.is_closed():
            self._page = next(iter(self._context.pages), None) or await self._context.new_page()
        return self._page

    def _forget_context(self, context: BrowserContext) -> None:
        if self._context is context:
            self._context = self._page = None

    async def close(self) -> None:
        async with self._lock:
            await self._shut_down()

    async def disconnect(self) -> None:
        """Close the browser and delete the saved session."""
        async with self._lock:
            await self._shut_down()
            # The path is configurable: only ever delete a Chromium profile.
            if self._is_profile():
                shutil.rmtree(self.profile)

    async def _shut_down(self) -> None:
        try:
            if self._context:
                await self._context.close()
        finally:
            if self._driver:
                await self._driver.stop()
            self._page = self._context = self._driver = None

    def _is_profile(self) -> bool:
        return (self.profile / "Local State").is_file()

    @property
    def has_session(self) -> bool:
        """Whether there is a browser session to disconnect."""
        return self.is_open or self._is_profile()

    async def open_login(self) -> None:
        async with self._lock:
            page = await self._browser_page()
            await page.goto(HOME, wait_until="domcontentloaded")
            await page.bring_to_front()

    @property
    def is_open(self) -> bool:
        """Whether the browser window is open (status checks never launch it)."""
        return self._context is not None

    async def logged_in_username(self) -> str | None:
        """The signed-in username, read from the current page without navigating."""
        if not self.is_open or not await self.is_logged_in():
            return None
        async with self._lock:
            page = await self._browser_page()
            link = page.get_by_role("link", name=PROFILE_LINK).or_(
                page.locator("a[href]").filter(has=page.get_by_role("img", name=PROFILE_IMAGE))
            ).first
            try:
                path = (await link.get_attribute("href", timeout=2_000) or "").rstrip("/")
            except Error:
                return None
            match = USER_PATH.fullmatch(path)
            return match[1].lower() if match else None

    async def is_logged_in(self) -> bool:
        async with self._lock:
            page = await self._browser_page()
            return (
                urlsplit(page.url).netloc == urlsplit(HOME).netloc
                and await safety_brake(page) is None
                and await page.locator(SIGNED_IN).first.is_visible()
            )

    async def scan(self, cancelled, progress, sleep=asyncio.sleep):
        async with self._lock:
            page = await self._browser_page()
            try:
                await scan_checkpoint(page, cancelled)
                await page.goto(HOME, wait_until="domcontentloaded")
                await scan_checkpoint(page, cancelled)
                link = page.get_by_role("link", name=PROFILE_LINK).or_(
                    page.locator("a[href]").filter(has=page.get_by_role("img", name=PROFILE_IMAGE))
                ).first
                await link.wait_for(timeout=8000)
                path = (await link.get_attribute("href") or "").rstrip("/")
                if not USER_PATH.fullmatch(path):
                    raise ScanStopped("incomplete")
                await scan_checkpoint(page, cancelled)
                await link.click(timeout=8000)
                counts = {}
                links = {}
                for kind in RELATIONS:
                    await scan_checkpoint(page, cancelled)
                    if page.url.rstrip("/") != HOME + path:
                        raise ScanStopped("incomplete")
                    counter = page.locator(PROFILE_HEADER).locator(f'a[href="{path}/{kind}/"]')
                    title = counter.locator(COUNTER_TITLE).first
                    value = await counter.inner_text(timeout=8000)
                    if await title.count():
                        value = await title.get_attribute("title") or value
                    counts[kind] = profile_count(value)
                    links[kind] = counter
                lists = []
                for kind in RELATIONS:
                    names = await self._read_dialog(page, kind, links[kind], counts[kind],
                                                    cancelled, progress, sleep)
                    lists.append(names)
                await scan_checkpoint(page, cancelled)
                return tuple(lists)
            except Error:
                await scan_checkpoint(page, cancelled)
                raise ScanStopped("incomplete") from None

    async def _read_dialog(self, page, kind, link, total, cancelled, progress, sleep):
        names = set()
        responses = []

        def receive(response):
            url = urlsplit(response.url)
            match = LIST_PATH.fullmatch(url.path)
            if url.netloc == urlsplit(HOME).netloc and match and match[2] == kind:
                responses.append(response)

        page.on("response", receive)
        try:
            await scan_checkpoint(page, cancelled)
            progress(kind, 0, total)
            if not total:
                return names
            await link.click(timeout=8000)
            dialog = page.locator(DIALOG)
            await dialog.wait_for(timeout=8000)
            idle = 0
            json_names = set()
            while True:
                await scan_checkpoint(page, cancelled)
                previous = len(names)
                while responses:
                    response = responses.pop(0)
                    if response.status == 429:
                        raise ScanStopped(Status.BLOCKED.value)
                    if response.status == 401:
                        raise ScanStopped(Status.LOGGED_OUT.value)
                    try:
                        body = await response.json()
                    except (Error, ValueError):
                        continue
                    users = body.get("users") if isinstance(body, dict) else None
                    if isinstance(users, list):
                        for user in users:
                            name = user.get("username") if isinstance(user, dict) else None
                            if isinstance(name, str) and USER_PATH.fullmatch("/" + name):
                                json_names.add(name.lower())
                if json_names:
                    names = json_names
                else:
                    names.update(await dialog.evaluate(DIALOG_ROWS))
                progress(kind, len(names), total)
                await scan_checkpoint(page, cancelled)
                if len(names) == total:
                    break
                idle = idle + 1 if previous == len(names) else 0
                if idle >= 3:
                    # The list stopped growing: accept it only if it is close enough.
                    if not names or abs(total - len(names)) > scan_tolerance(total):
                        raise ScanStopped("incomplete")
                    break
                await dialog.evaluate(SCROLL_DIALOG)
                await sleep(random.uniform(2, 5))
            await page.keyboard.press("Escape")
            await dialog.wait_for(state="hidden", timeout=3000)
            return names
        finally:
            page.remove_listener("response", receive)

    async def unfollow(self, username: str) -> Result:
        if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", username) or username in {".", ".."}:
            return Result(Status.ERROR, "Invalid username.")
        async with self._lock:
            page = None
            try:
                page = await self._browser_page()
                target = f"{HOME}/{username}/"
                response = await page.goto(target, wait_until="domcontentloaded")
                brake = await safety_brake(page)
                if brake:
                    return Result(brake)
                if response and response.status == 404:
                    return Result(Status.NOT_FOUND)
                return await self._act(page, target)
            except Error:
                if page and not page.is_closed():
                    try:
                        brake = await safety_brake(page)
                        if brake:
                            return Result(brake)
                    except Error:
                        pass
                return Result(Status.ERROR, "Could not verify the profile status.")

    async def _act(self, page: Page, target: str) -> Result:
        header = page.locator(PROFILE_HEADER)
        follow = header.get_by_role(BUTTON, name=FOLLOW)
        following = header.get_by_role(BUTTON, name=FOLLOWING)
        requested = header.get_by_role(BUTTON, name=REQUESTED)
        menu = page.get_by_text(UNFOLLOW, exact=True).filter(visible=True)
        missing = page.get_by_text(MISSING)
        async def check_target():
            brake = await safety_brake(page)
            if brake:
                return Result(brake)
            if page.url.rstrip("/").lower() != target.rstrip("/").lower():
                return Result(Status.ERROR, "Instagram opened a different profile.")
            return None

        await following.or_(follow).or_(requested).or_(missing).filter(
            visible=True
        ).first.wait_for(timeout=8_000)
        if brake := await safety_brake(page):
            return Result(brake)
        if await missing.first.is_visible():
            return Result(Status.NOT_FOUND)
        # Public profiles render a normal "Follow" header when logged out, so
        # require the signed-in navigation before trusting the button state.
        try:
            await page.locator(SIGNED_IN).first.wait_for(timeout=5_000)
        except TimeoutError:
            return Result(Status.LOGGED_OUT)
        if result := await check_target():
            return result
        if await follow.is_visible() or await requested.is_visible():
            return Result(Status.ALREADY_NOT_FOLLOWING)

        await following.click(timeout=3_000)
        await menu.wait_for(timeout=8_000)
        if result := await check_target():
            return result
        await menu.click(timeout=3_000)
        try:
            await follow.wait_for(timeout=4_000)
        except TimeoutError:
            # Private accounts ask for a second "Unfollow" confirmation.
            if not await menu.count():
                raise
            if result := await check_target():
                return result
            await menu.last.click(timeout=3_000)
            await follow.wait_for(timeout=8_000)
        await page.wait_for_timeout(SETTLE_MS)
        if result := await check_target():
            return result
        if not await follow.is_visible():
            return Result(Status.ERROR, "Instagram reverted the change.")
        return Result(Status.DONE)
