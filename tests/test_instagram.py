"""Exercise Playwright selectors against synthetic, fully intercepted pages."""

from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from reciprocal import instagram
from reciprocal.instagram import InstagramSession, Status

NAV = '<nav><a href="/direct/inbox/">Messages</a></nav>'


@pytest_asyncio.fixture
async def browser_session(monkeypatch):
    async with async_playwright() as driver:
        browser = await driver.chromium.launch()
        page = await browser.new_page()
        session = InstagramSession()
        monkeypatch.setattr(session, "_browser_page", AsyncMock(return_value=page))
        monkeypatch.setattr(instagram, "SETTLE_MS", 50)

        async def serve(html):
            await page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))

        yield session, page, serve
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("following,menu,follow", [
    ("Following", "Unfollow", "Follow"), ("Siguiendo", "Dejar de seguir", "Seguir"),
])
async def test_verified_unfollow(browser_session, following, menu, follow):
    session, page, serve = browser_session
    await serve(NAV + f"""
        <main><header><button id="state" onclick="action.hidden=false">{following}</button></header>
        <button id="action" hidden onclick="state.textContent='{follow}'; this.hidden=true">{menu}</button>
        <aside><button>{follow}</button></aside></main>
    """)
    assert (await session.unfollow("test.account")).status == Status.DONE
    assert await page.locator("#state").inner_text() == follow


@pytest.mark.asyncio
@pytest.mark.parametrize("html,status", [
    (NAV + "<main><header><button>Follow</button></header></main>", Status.ALREADY_NOT_FOLLOWING),
    (NAV + "<main><header><button>Follow Back</button></header></main>", Status.ALREADY_NOT_FOLLOWING),
    (NAV + "<main><header><button>Seguir también</button></header></main>", Status.ALREADY_NOT_FOLLOWING),
    (NAV + "<main><header><button>Solicitado</button></header></main>", Status.ALREADY_NOT_FOLLOWING),
    ("<main><header><button>Follow</button></header></main>", Status.LOGGED_OUT),
    ("<h1>Vuelve a intentarlo más tarde</h1>", Status.BLOCKED),
    ("<h1>Esta página no está disponible.</h1>", Status.NOT_FOUND),
    ("<h1>Intentá más tarde</h1>", Status.BLOCKED),
    ("<h1>Action blocked</h1>", Status.BLOCKED),
    ("<h1>Confirm your identity</h1>", Status.CHALLENGE),
    ('<input name="username">', Status.LOGGED_OUT),
])
async def test_outcomes(browser_session, html, status):
    session, _, serve = browser_session
    await serve(html)
    assert (await session.unfollow("example")).status == status


@pytest.mark.asyncio
async def test_failed_verification(browser_session):
    session, _, serve = browser_session
    await serve(NAV + """
        <main><header><button>Following</button></header></main>
        <button>Unfollow</button><aside><button>Follow</button></aside>
    """)
    result = await session.unfollow("example")
    assert result.status == Status.ERROR
    assert result.message


@pytest.mark.asyncio
async def test_manual_login_check(browser_session):
    session, page, serve = browser_session
    await serve('<input name="username">')
    await session.open_login()
    assert not await session.is_logged_in()
    await page.set_content('<a href="/direct/inbox/">Messages</a>')
    assert await session.is_logged_in()


@pytest.mark.asyncio
async def test_block_after_confirmation_overrides_follow_state(browser_session):
    session, _, serve = browser_session
    await serve(NAV + """
        <main><header><button id="state">Following</button></header></main>
        <button onclick="state.textContent='Follow'; warning.hidden=false">Unfollow</button>
        <h2 hidden id="warning">Try again later</h2>
    """)
    assert (await session.unfollow("example")).status == Status.BLOCKED


@pytest.mark.asyncio
async def test_redirect_to_another_profile_stops_before_click(browser_session):
    session, page, serve = browser_session
    await serve("""
        <script>history.replaceState(null, '', '/another.profile/')</script>
        <nav><a href="/direct/inbox/">Messages</a></nav>
        <main><header><button onclick="this.remove()">Following</button></header></main>
    """)
    assert (await session.unfollow("example")).status == Status.ERROR
    assert await page.get_by_role("button", name="Following").is_visible()


@pytest.mark.asyncio
async def test_button_name_with_icon_label(browser_session):
    session, page, serve = browser_session
    await serve(NAV + """
        <main><header><button id="state" onclick="action.hidden=false">Following
          <svg aria-label="Down chevron icon" role="img"></svg></button></header>
        <button id="action" hidden onclick="state.textContent='Follow'; this.hidden=true">Unfollow</button></main>
    """)
    assert (await session.unfollow("test.account")).status == Status.DONE


@pytest.mark.asyncio
async def test_private_account_second_confirmation(browser_session):
    session, page, serve = browser_session
    await serve(NAV + """
        <main><header><button id="state" onclick="menu.hidden=false">Siguiendo</button></header>
        <button id="menu" hidden onclick="this.hidden=true; second.hidden=false">Dejar de seguir</button>
        <div role="dialog" id="second" hidden><button
          onclick="state.textContent='Seguir'; second.hidden=true">Dejar de seguir</button></div></main>
    """)
    result = await session.unfollow("private.account")
    assert result.status == Status.DONE, result.message


@pytest.mark.asyncio
async def test_late_block_notice_is_not_done(browser_session, monkeypatch):
    session, _, serve = browser_session
    monkeypatch.setattr(instagram, "SETTLE_MS", 600)
    await serve(NAV + """
        <main><header><button id="state">Following</button></header></main>
        <button onclick="state.textContent='Follow'; setTimeout(() => {
          warning.hidden=false; state.textContent='Following'}, 200)">Unfollow</button>
        <h2 hidden id="warning">Try again later</h2>
    """)
    assert (await session.unfollow("example")).status == Status.BLOCKED


def test_closed_window_is_forgotten():
    session = InstagramSession()
    context = object()
    session._context, session._page = context, object()
    session._forget_context(object())
    assert session._context is context
    session._forget_context(context)
    assert session._context is None and session._page is None
