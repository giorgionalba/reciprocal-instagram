# Agent instructions

## Source of truth
- What to build: `docs/plans/2026-12-04-unfollow-tool-design.md` (feature specification). Build stage by stage (section 10, "Stages"). Don't add features the spec lists as non-goals.
- How it looks: `design/HANDOFF.md`. The `design/*.dc.html` files are visual references in a Claude Design format: translate them to Jinja templates + HTMX. Never copy their runtime (`<x-dc>`, `<sc-for>`, `DCLogic`).

## Language
- Code, identifiers, comments, docstrings, commit messages, PR titles and descriptions: **English**.
- User-facing UI copy and documentation: **English**. Translate the copy in the design references.

## Commits and PRs
- Conventional Commits: `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`, `build:`, `ci:`. Optional scope, e.g. `feat(worker): add daily unfollow limit`.
- Small commits, one logical change each.
- Work on a branch per stage and open a PR to `main`. Don't push to `main` directly.

## Stack
- Python 3.12, dependencies with `uv`. FastAPI, Jinja2 + HTMX, Playwright (persistent browser profile), SQLite.
- Keep all Instagram selectors in `src/reciprocal/instagram.py` and support both Spanish and English Instagram UI.

## Safety rules (never break these)
- Never ask for, store or log the user's Instagram password. The user logs in by hand in the Playwright window.
- Never add a bulk action that unfollows without review: "Queue all" must leave the queue paused so the user can cancel accounts before resuming.
- Keep the automatic pause on blocks. The user removed the pause between unfollows and the daily limit; both stay configurable in `config.py`.
- `browser-profile/` and the SQLite database hold the user's session and data: they stay git-ignored.

## Tests
- `uv run pytest` must pass before each commit.
- Unit-test the importer, the queue and the limits with a mocked `instagram.py`. Never run tests against real Instagram.
