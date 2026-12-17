# Session inactivity timeout

WebCAF signs a person out after a period of inactivity. The server decides when a
session has expired. The browser shows a warning and reports activity, but it cannot
keep alive a session that the server has ended.

## Settings

| Environment variable | Setting | Default | Meaning |
|---|---|---|---|
| `USER_IDLE_TIMEOUT_SECONDS` | `USER_IDLE_TIMEOUT` | `900` (15 minutes) | Inactivity before a main-service session expires. |
| `USER_IDLE_WARNING_SECONDS` | `USER_IDLE_WARNING` | `120` (2 minutes) | How long before expiry the warning appears, and the length of its countdown. |

With the defaults the warning appears after 13 minutes of inactivity. The warning must
be more than 0 and shorter than the timeout, or the application refuses to start.
Change these values only when Product and Security have agreed.

Django Admin staff are not covered by these settings. They keep the 90 minutes they
had before (`ADMIN_IDLE_TIMEOUT`), and see no warning. Their sessions are handled
separately (CS-566).

## How the server enforces it

The session, held in Redis/Valkey and shared by every application instance, stores the
time of the last recognised activity (`last_activity`). `CafSessionTimeoutMiddleware`
in `webcaf/session.py` checks it on every request:

- If the session has been idle for the timeout or longer, the request is refused. The
  session is ended there and then: it is deleted from the store, and the browser is
  redirected to `/session-expired/`, which ends the provider session and shows the
  automatic sign-out page.
- Otherwise the request is recognised activity and the timeout restarts in full.

The first request made with an expired session ends it, whatever it was asking for: a
page, a form, `/session/status/` or `/session/renew/`. It does not matter whether the
browser follows the redirect. Later requests with the same cookie are signed out and
are sent to sign-in, and changing the timeout setting afterwards cannot bring the
session back. A request that was in flight when a session was deleted cannot save it
back. Signing in starts the timeout, even before a page has been opened.

Nothing in this depends on JavaScript. Closing the browser, sleep, lost connectivity or
disabled JavaScript only mean no activity is reported, so the session expires on time.
Without JavaScript the page reloads itself two seconds after the timeout, and the
server signs the person out. Expiry does not change any saved data.

## Session addresses

| Address | Method | What it does |
|---|---|---|
| `/session/status/` | GET | Says whether the session is active and how many seconds are left. Does not extend the session. |
| `/session/renew/` | POST, with CSRF token | Restarts the timeout for the caller's own session and returns the same answer. |

Active: `200 {"active": true, "remaining_seconds": 900, "warning_seconds": 120}`.
Not active: `401 {"active": false, "reason": "expired"}` or `"signed-out"`.

A Django Admin session is answered as `"signed-out"` and is left untouched.

Both act only on the session in the request's own cookie. They return durations, not
clock times, so the browser's clock does not matter. Neither request counts as activity
just by being made, and neither is cached.

## What the browser does

`webcaf/static/webcaf/js/session-timeout.js` is loaded on signed-in main-service pages.

- **Activity.** Clicks, keystrokes, scrolling, touches and form changes in a WebCAF
  page are recognised activity. They are reported with `/session/renew/` at most once
  every quarter of the warning period (30 seconds by default), so the server's
  deadline can be up to that much earlier than the last keystroke. Activity outside
  WebCAF is not seen and does not renew the session.
- **Warning.** When the warning is due the script first asks `/session/status/`, so the
  warning and its countdown use the server's deadline. It follows the HMRC "Service timeout"
  pattern, because GOV.UK Frontend has no timeout component. Selecting Stay signed in, or any
  other recognised activity, renews the session. Sign out in the warning is the same
  sign-out as the header. The warning closes when the server
  confirms.
- **Expiry.** When the countdown ends the script asks the server again. If the session
  has expired the browser goes to `/session-expired/`.
- **Other tabs.** Tabs share one session. A tab that renews or leaves tells the others
  to ask the server again; they never trust the message itself. A tab whose session
  was signed out elsewhere goes to the sign-out confirmation page.
- **Returning.** When a tab becomes visible again, is restored from the back/forward
  cache, or comes back online, it asks the server for the current state.

The warning's wording and layout are provisional until the approved design is added.
