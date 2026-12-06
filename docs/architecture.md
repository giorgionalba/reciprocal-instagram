# Recíproco architecture

Recíproco runs as a small monolith on your computer. One Python process serves the web
interface, stores data, and manages the browser. This document describes the trade-offs
behind those choices. For what the app does, see the [feature specification](plans/2026-12-04-unfollow-tool-design.md).

## 1. System overview

```mermaid
flowchart LR
    U["Your browser<br/>localhost:8000"]
    subgraph P["One Python process (uv run app)"]
        direction TB
        W["FastAPI + Jinja + HTMX<br/>main.py"]
        I["Importer<br/>importer.py"]
        Q["Queue worker<br/>worker.py"]
        S["Scanner<br/>scanner.py"]
        A["Instagram adapter<br/>instagram.py"]
    end
    DB[("SQLite<br/>reciprocal.db")]
    B["Visible Chromium window<br/>profile in browser-profile/"]
    IG(("instagram.com"))

    U -- "HTML fragments (HTMX)" --> W
    W --> I
    W --> Q
    W --> S
    I --> DB
    Q --> DB
    S --> DB
    W --> DB
    Q --> A
    S --> A
    A --> B --> IG
```

| Module | Responsibility | Instagram dependency |
|---|---|---|
| `main.py` | HTTP routes, templates, and worker startup and shutdown | Uses the adapter |
| `importer.py` | Reads ZIP or JSON exports and computes the accounts that do not follow you back | Export format |
| `db.py` | SQLite schema and list queries | None |
| `worker.py` | Queue, pacing, daily limits, and automatic pauses | Action results (`Status`) |
| `scanner.py` | Scan orchestration, progress, cancellation, and publication | Browser session |
| `instagram.py` | Playwright sign-in, unfollows, scans, and selectors | Owns all interaction with the Instagram website |

## 2. Local and hosted deployment

The app runs locally for one user. A hosted service was considered as an alternative.

| | Local | Hosted |
|---|---|---|
| Sign-in | You enter your credentials directly on Instagram in the local browser | The service would need access to your Instagram session |
| Network | Browser activity originates from your computer | Activity would originate from the service infrastructure |
| Cost | No hosting costs | Servers, domain name, and database |
| Availability | The app must be running for the queue to advance | Can run continuously |
| Accounts | One local user | Multiple users |

Local operation keeps the browser session on your computer. A stopped queue remains
in SQLite and is available the next time you open the app. A hosted multi-user product
would need its own authentication, isolation between accounts, shared queues, and a
review of Instagram's terms.

## 3. Process model

FastAPI serves the UI and starts the worker as an `asyncio` task on the same event loop
in the `lifespan` function in `main.py`. A common alternative for background work is a
web process, a broker such as Redis or RabbitMQ, and separate workers such as Celery,
RQ, or Dramatiq.

```mermaid
flowchart LR
    subgraph Local["One process"]
        direction LR
        F1["FastAPI"] --- T1["asyncio task<br/>worker.run()"]
        T1 --- D1[("SQLite")]
    end
    subgraph Separate["Separate web and worker processes"]
        direction LR
        F2["FastAPI"] --> R[("Redis")]
        R --> C["Celery worker<br/>separate process"]
        C --> D2[("PostgreSQL")]
        F2 --> D2
    end
```

| | One process | Web, broker, and workers |
|---|---|---|
| Setup | Python | Python, a broker, and supervised processes |
| Startup | `uv run app` | Docker Compose or multiple terminals |
| Horizontal scaling | One worker | Additional workers |
| Browser sharing | Shared object in memory | Requires coordination across processes |

The queue processes one Instagram account at a time, so parallel CPU capacity is
unlikely to help. The worker and scanner share one `InstagramSession` and one
browser profile. Routes that access the shared worker connection are asynchronous.
Synchronous routes use their own SQLite connection.

## 4. Frontend

Jinja renders HTML on the server, and HTMX handles dynamic updates. A single-page
application in React, Vue, or Svelte would typically consume a JSON API and maintain
a second copy of the state in the browser.

```html
<button hx-post="/accounts/example.account/unfollow"
        hx-target="#row-example-account" hx-swap="outerHTML">Unfollow</button>
```

The server renders the updated row with the **Queued** status and HTMX replaces it.

| | HTMX | React SPA |
|---|---|---|
| Languages | Python and HTML | Python and TypeScript |
| Build | HTMX is a vendored file in `static/` | Bundler and front-end dependencies |
| State | Server-side in SQLite | Server state mirrored in the browser |
| Rich interactions | More custom work for rich editors and drag-and-drop | Front-end tooling is designed for such interactions |

The queue worker already owns account status and daily counters on the server.
Rendering those values directly keeps the UI in sync with SQLite.

### Live updates

The daily panel polls every two seconds through `hx-trigger="every 2s"` in
`_day.html`. The `/live` response updates the panel and uses out-of-band swaps
(`hx-swap-oob`) to update the alert, headline count, and account rows by ID. It
sends rows changed since the previous request (`?since=`) and the row being
processed. Resending hundreds of queued rows on every poll slowed down the page.

WebSockets and Server-Sent Events support server-initiated updates but require a
persistent connection, reconnect handling, and more code. A small request to
`localhost` every two seconds serves the single-user interface. SSE would be an
option if the app had many simultaneous clients.

## 5. Storage

SQLite stores the app's data in `reciprocal.db` with write-ahead logging (WAL).
PostgreSQL was the primary alternative.

| | SQLite | PostgreSQL |
|---|---|---|
| Installation | Included with Python | Separate server or Docker container |
| Backup | SQLite backup API or a file copy after closing the app | `pg_dump` |
| Concurrent writes | One writer at a time | Multiple writers |
| Multiple users or hosts | Intended for one local app | Supports shared server access |

For one user, a few thousand rows, and infrequent writes, SQLite is sufficient.
WAL allows the web routes to read while the worker writes.

The database stores timestamps as local ISO text. The optional daily limit follows
the user's local day, so a query can compare `created_at` with local midnight.
Users in multiple time zones would need a different approach.

## 6. Persistent queue

The `queue` table stores each job's position. The worker is an `asyncio` loop that
takes the first waiting row. An in-memory `asyncio.Queue` would lose jobs on restart.
A broker such as Redis or RabbitMQ is another way to persist jobs, at the cost of
another running service.

This is a database-backed job queue, similar to Solid Queue for Rails or the
database backend of Django Q. For small workloads, the existing database can
persist jobs alongside the rest of the app's state.

### Account lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending: Present in an export or scan
    pending --> queued: Select Unfollow
    queued --> pending: Select Cancel
    queued --> processing: Worker picks up the account
    processing --> done: Instagram confirms Follow
    processing --> not_following: Instagram already shows Follow
    processing --> not_found: Profile is unavailable
    processing --> error: Action failed
    processing --> queued: Block, verification, or expired session
```

When Instagram interrupts an action, the worker returns the account to the front
of the queue and pauses. The account remains available when you resume.

### Recovery after an interruption

If the app closes mid-action, the account remains `processing` in SQLite. On startup,
`Worker._restore()` returns it to `queued`. The worker also restores any configured
delay before the next unfollow and restores an automatic pause after a block.
Restarting the app does not bypass those safeguards.

### Request and execution

Selecting **Unfollow** inserts a queue entry and wakes the worker with
`Worker.wake()`. The HTTP response can return the queued row immediately. In the
background, the worker opens the profile, performs the action, and checks the
result.

## 7. Instagram integration

Playwright controls a visible Chromium window. The browser saves its profile in
`browser-profile/`, and you sign in manually.

| Approach | Trade-off |
|---|---|
| Instagram Graph API | Does not support this app's unfollow or personal following-list operations |
| Unofficial API clients | May need credentials and depend on unsupported app interfaces |
| Direct HTTP requests | Depend on browser cookies and internal endpoints that can change |
| Headless browser | Removes the visible browser used for manual sign-in and troubleshooting |
| Visible browser with a persistent profile | Retains your local browser session and lets you see what is happening |

### Reading lists during a scan

`instagram.py` listens for structured responses from the page with
`page.on("response")` while scrolling the lists. The page makes the requests.
The scanner uses the DOM as a fallback when structured responses are unavailable.

### Adapter and selectors

`instagram.py` acts as an adapter between the app and Instagram. The worker calls
`unfollow("example.account")` and gets a `Result` with a `Status`, such as `done`,
`blocked`, or `logged_out`. All English and Spanish Instagram selectors are defined
in `instagram.py`.

```mermaid
flowchart LR
    W["worker.py"] -- "unfollow(username)" --> P{{"InstagramClient<br/>(Protocol)"}}
    P -. implemented by .-> R["InstagramSession<br/>(Playwright)"]
    P -. implemented by .-> F["FakeInstagram<br/>(tests)"]
```

`InstagramClient` in `worker.py` is a Python `Protocol`. Any object with a compatible
`unfollow()` method can serve as the client. Tests supply a fake client that returns
outcomes such as `BLOCKED` or `ERROR` to exercise the queue, limits, and pauses.

## 8. Automatic pauses

A circuit breaker suspends requests when an external service starts failing.
The worker uses that pattern for Instagram actions.

| Trigger | Response |
|---|---|
| Instagram asks you to try again later or blocks an action | Pause until you select **Resume** |
| Verification challenge | Pause |
| Login screen indicates the session ended | Pause |
| Three consecutive errors | Pause |
| Configured daily limit is reached | Wait until local midnight |

The queue requires a manual resume after an Instagram restriction. The configured
daily limit represents a quota and resets automatically. The scanner shares the
browser and the safeguards. When a scan detects a block, it calls
`Worker.brake()` to pause the queue.

## 9. Sources for the account list

- **Official export** (`importer.py`). Reads a file provided by Instagram. It can
  be imported offline and may be out of date by the time it arrives.
- **Browser scan** (`scanner.py`). Reads the current lists through the browser.
  Large accounts can take several minutes.

Both update which accounts are in the current list via `in_current_export`. Reimporting
preserves the kept list, action history, and each account's status.

### Publishing results

A canceled or incomplete scan leaves the previous list in place. Partial follower
data could otherwise make an actual follower appear as a non-follower.

The scanner reserves a row in `imports` with `complete = 0` before starting.
Once the scan succeeds, one transaction updates the current account list and
marks the import `complete = 1`.

### Comparing scan counts

Instagram can count unavailable accounts that never appear in a dialog. After the
list stops growing, the scan accepts a gap of at most 1% of the profile count,
with a minimum allowance of two accounts. The UI reports the discrepancy, for
example, “Instagram did not show 2 followers.”

## 10. Testing

Tests use dependency injection to substitute external or slow components. Automated
tests never contact Instagram.

| Component | Runtime | Tests |
|---|---|---|
| Instagram | `InstagramSession` with Playwright | `FakeInstagram` or local HTML loaded in Chromium |
| Clock | `datetime.now` | An adjustable fake clock |
| Delay | `asyncio.sleep` | A function that returns immediately |
| Randomized pacing | `random.Random()` | A generator with a fixed seed |

These substitutes let tests verify cases such as pausing at the daily limit and
continuing the next day without waiting for a real midnight.

## 11. Future scaling

| Current design | Possible multi-user design | Reason |
|---|---|---|
| SQLite | PostgreSQL | Concurrent writes across users |
| Worker in the web process | Separate workers with a broker | Scaling and failure isolation |
| Two-second polling | Server-Sent Events | Many open browser tabs |
| One browser profile | An isolated profile per user | Session separation |
| Local timestamps | UTC plus each user's time zone | Daily limits across time zones |

A multi-user design would still benefit from the isolated Instagram adapter, a
persistent queue, explicit resumes after blocks, and the rule that partial scans
cannot replace the current list.

## Glossary

- **Monolith.** One application deployed as a unit.
- **Event loop / `asyncio`.** Schedules tasks while others wait for network, disk, or timers.
- **HTMX.** Lets HTML elements make requests and replace parts of a page with the response.
- **Out-of-band swap.** An HTMX response updates other elements by ID alongside the main target.
- **Database-backed job queue.** Pending jobs are rows in a database table.
- **Adapter.** Translates between application code and an external system so their details stay separate.
- **Python `Protocol`.** Defines which methods an object must provide to fit an interface.
- **Circuit breaker.** Suspends calls to an external service when it fails.
- **Fail-safe.** Moves the system to a safer state when an operation fails or its result is uncertain.
- **Dependency injection.** Supplies components, such as clocks and browsers, as parameters so tests can replace them.
