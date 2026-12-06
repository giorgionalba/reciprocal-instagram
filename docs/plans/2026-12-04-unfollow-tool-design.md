# Specification for a local Instagram unfollow tool

Date: 2026-12-04 · Status: **Approved**

## 1. Purpose

Recíproco runs on your computer and shows the Instagram accounts you follow that do
not follow you back. Select **Unfollow** next to an account to queue it. In the
background, the app opens the profile in a browser using your signed-in Instagram
session and verifies the unfollow. This saves the repetitive work of finding each
profile and performing the action manually.

The intended result is a quickly reviewable list and verified unfollows for the
accounts you select, with your credentials entered directly on Instagram.

## 2. Goals and scope

### Goals

- Show a searchable list of accounts that do not follow you back.
- Build the list from an official export or a browser scan of your profile.
- Queue individual unfollows immediately and process them in the background.
- Let users keep following selected accounts and remove them from review.
- Show each account's status and the day's progress.

### Out of scope for v1

- Filtering by content category.
- Bulk unfollowing without an opportunity for review. **Queue all** pauses the
  queue so you can cancel accounts before resuming.
- Cloud deployment, multiple users, and a mobile app.
- Following accounts, analyzing metrics, or other Instagram actions.

### Outcomes to avoid

- Instagram blocking or restricting the account.
- Recíproco requesting, storing, or sending the user's Instagram password.
- Unfollowing accounts the user did not choose.

## 3. Product decisions

- **Deployment.** Run locally with Python and Playwright.
- **Unfollows.** After you queue an account, the worker handles the browser interaction.
- **Tooling.** The project was developed with T3 Code. The app has no runtime dependency on it.
- **Storage.** Use SQLite for a single local user. It requires neither a database server nor Docker.
- **Queue defaults.** No delay between unfollows and no daily unfollow cap. Both are configurable in `config.py`.
- **Names.** The app is **Recíproco**, the Python package is `reciprocal`, and the public GitHub repository is `reciprocal-instagram`.
- **Language.** Code, comments, documentation, interface copy, commit messages, and pull requests use English. Commits follow Conventional Commits.
- **Data sources.** The official JSON export is the primary source. It can take time to arrive and become out of date. The browser scan is an alternative for current data and takes longer on large accounts.
- **Browser session.** Playwright runs a visible Chromium window with a persistent local profile. The user signs in manually and can see what the browser does.

## 4. Technical decisions

| Topic | Decision | Rationale |
|---|---|---|
| Python and dependencies | Python 3.12 with `uv` | A single tool manages the runtime and dependencies |
| Web backend | FastAPI | Lightweight asynchronous web routing |
| Frontend | Jinja-rendered HTML and HTMX, served by FastAPI | A browser UI without a separate build |

### Browser scan

| Topic | Decision | Rationale |
|---|---|---|
| Reading lists | Listen to the JSON responses the page receives while scrolling, with the DOM as a fallback | The page supplies structured data through its existing requests |
| Pace | Random delay of two to five seconds between scrolls | Limit the rate of loading more results |
| Frequency | Up to two scan attempts per day | Large accounts can require many requests |
| Queue coordination | Hold the queue during a scan and release the scan hold when it finishes | The worker and scanner share one browser session |

## 5. User workflow

1. Run `uv run app` and open <http://localhost:8000>.
2. Select **Connect Instagram** to sign in manually in a Chromium window. The session is saved in `./browser-profile/`. An export can be imported before signing in.
3. Load account data in either of these ways:
   - In Instagram, go to **Accounts Center → Your information and permissions → Export your information**. Request **Followers and following** for **All time** in **JSON** format. Upload the ZIP or the individual JSON files.
   - Select **Scan Instagram** and follow the progress while the browser reads your followers and following lists.
4. Select **Review accounts** to open the list.
5. Select **Unfollow** for each account you want to queue. The row changes to **Queued** immediately. The worker processes one account at a time.
6. The row updates as the worker processes it, without a full page reload.

## 6. Features

### 6.1 Import an export

- Accept the complete ZIP or individual files such as `followers_1.json`, `followers_2.json`, and `following.json`.
- Support Instagram export format variants, including usernames in `string_list_data[].value` or `title`.
- Compute following minus followers, comparing usernames in lowercase.
- Store and show the export date, for example, “Export from Dec 2, 2026.”
- Preserve the kept list and action history when importing a newer export.

### 6.2 Scan Instagram

- Offer **Scan Instagram** on the setup page and the main list.
- Open the signed-in profile. Read the **Following** dialog first, then the **Followers** dialog.
- Collect usernames from the structured responses received while the page scrolls. Fall back to the DOM when those responses are unavailable.
- Show live progress using the total from the profile counter, for example, “Reading following: 420 of 1,204.”
- Support **Cancel scan**. A canceled or incomplete scan leaves the previous list in place because partial follower data can give misleading results.
- On success, update the list, preserve kept accounts and history, and show the scan time, for example, “Scanned on Dec 4, 14:30.”
- Preserve any follow dates from a previous export. A scan does not supply follow dates.
- Use the pacing and frequency in section 4 and share the safeguards in section 6.4.

### 6.3 Review the list

- Show the username and profile link, follow date when available, status, and actions.
- Search by username and sort by date or username.
- **Unfollow** queues the account.
- **Keep** removes the account from the review list. Undo this from the **Kept** tab.
- **Cancel** removes an account while it is waiting in the queue.
- Show how many accounts do not follow back, the number unfollowed today, the queue length, and **Pause** or **Resume**.

### 6.4 Queue and worker

Selecting **Unfollow** immediately returns a row marked **Queued**. The worker
handles accounts one at a time in queue order. The queue persists in SQLite across
restarts. The app must be running to process it. If a configured daily limit is
reached, the remaining accounts wait for the next local day.

For each queued account:

1. Open `https://www.instagram.com/<username>/`.
2. Check the follow state. If the profile already offers **Follow**, record that you were already not following it. If the profile is unavailable, record that outcome.
3. Select **Following**, then **Unfollow**. Handle the confirmation when Instagram requires it.
4. Verify the profile now offers **Follow** before recording the action as complete.
5. Continue with the next queued account, respecting any configured delay.

The worker pauses and notifies the user when Instagram blocks an action, asks
the user to try again later, requests verification, or shows the sign-in screen.
Three consecutive errors also pause the worker. A configured daily cap holds
the queue until the next local day.

Keep all selectors in `src/reciprocal/instagram.py` and support Instagram in English
and Spanish.

## 7. SQLite data model

- `accounts`. Username, follow date, current-list membership, status, last error, and update time. Status values include `pending`, `queued`, `processing`, `done`, `not_following`, `not_found`, and `error`.
- `keep_list`. Username and the date it was added.
- `actions_log`. Username, action, result, and timestamp for the daily limit and history.
- `imports`. Source, data date, import time, counts, and completion flag.
- `queue`. Username, enqueue time, and position. Rows persist across restarts.

## 8. Repository layout

```text
reciprocal-instagram/
  pyproject.toml
  README.md               # Setup, usage, and project links
  src/reciprocal/
    main.py               # FastAPI routes and worker lifecycle
    importer.py           # Export parsing and account comparison
    db.py                 # SQLite schema and queries
    worker.py             # Queue, delays, limits, and safeguards
    instagram.py          # Playwright sign-in, unfollows, scans, and selectors
    scanner.py            # Scan progress, cancellation, and result publication
    templates/            # Jinja templates and HTMX
  tests/
    fixtures/             # Example exports in old and new formats
    test_importer.py
    test_worker.py        # Queue and limits with simulated Instagram
    test_scanner.py       # Complete, canceled, and blocked scans
```

Git ignores `browser-profile/` and the SQLite database because they contain local
session and account data.

## 9. Verification

- **Automated tests.** Cover formats, case-insensitive usernames, multiple export files, list computation, queue persistence, next-day rollover, daily limits, automatic pauses, and scan outcomes. All tests use simulated Instagram.
- **Manual verification.** Use a small set of test accounts to verify individual unfollows and compare scan totals against the profile counters.

## 10. Stages

1. Import an export, build the review list, and support keeping accounts.
2. Connect Playwright with a persistent profile and verify a single unfollow.
3. Add a persistent queue, configurable pacing and daily limits, automatic pauses, and live statuses.
4. Add browser scanning, progress, cancellation, and coordination with the queue.
5. Document setup and usage and complete the final tests.

## 11. Risks

- Automated Instagram activity can trigger restrictions. Review the [Instagram Terms of Use](https://help.instagram.com/581066165581870) before scanning or unfollowing.
- Changes to the Instagram website can break selectors. Keep the selectors isolated in `instagram.py`.
- Exports can become stale. Someone who followed you after the export can still appear in the review list until you refresh your data.
- A browser scan adds browser activity. Scan pacing, the daily scan limit, and automatic pauses limit how far a scan can proceed.
- Accounts with thousands of followers can take several minutes to scan. The export remains the recommended input for those accounts.

## 12. User interface

The [design handoff](../../design/HANDOFF.md) covers visual tokens, layouts, states,
and accessibility. The [list](../../design/Main.dc.html) and [setup](../../design/Setup.dc.html)
mockups are visual references. Implement the app in Jinja and HTMX, as described in
section 4.

## 13. Implementation choices

- Exact Playwright selectors.
- Implementation details for configurable pacing and limits.
