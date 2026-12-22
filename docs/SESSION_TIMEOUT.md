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

Signing in starts the timeout, so a session has a deadline before its first page.

These requests are checked but are not activity, so they do not restart the timeout:
HEAD and OPTIONS requests, browser prefetches (`Sec-Purpose` or `Purpose: prefetch`),
a page that does not exist (404, such as `/favicon.ico` or an
address without its final slash), a request that is refused (403, such as a form posted
without its CSRF token, or 405 for a method the page does not allow), `/session/status/`,
`/session-expired/`, and the automatic reload of a page without JavaScript (below). A
"Page not found" or refused page is made after the activity time has been put back, so
it shows the true time left.

The first request made with an expired session ends it, whatever it was asking for: a
page, a form, `/session/status/` or `/session/renew/`. It does not matter whether the
browser follows the redirect. The empty session left behind remembers that the
automatic sign-out is not finished, so the next page opened in that browser, however
much later, goes to `/session-expired/`, which ends the provider session and shows the
automatic sign-out page once. The provider is contacted only by that page, never by a
status, renew or refused request. Changing the timeout setting afterwards cannot bring
the session back.

Only a page someone opens finishes the sign-out. An icon, an image, a prefetch, an
address that does not exist or a HEAD request leaves it for the page the person opens
next (`Sec-Fetch-Dest` says what the browser is fetching; a request without it counts as
a page).

Every ended session is logged with its user, whichever request ended it.

For one minute after a session is ended, a request that still carries its cookie is told
the same thing: the session timed out. Another tab, or a request already on its way,
would otherwise look like someone who never signed in, and its answer would delete the
replacement cookie before the sign-out was finished. After a minute an old cookie is
simply not signed in. In neither case is it signed in or able to do anything.

If the session store cannot be reached, the request fails with a server error. It is not
treated as a missing session, so a brief outage does not sign anyone out or delete their
cookie, and the warning script asks again.

A page made into a PDF carries no warning and no reload.

Nothing in this depends on JavaScript. Closing the browser, sleep, lost connectivity or
disabled JavaScript only mean no activity is reported, so the session expires on time.
Without JavaScript a signed-in page reloads itself two seconds after the session would
expire. The reload address carries `idle-check=1`, which marks it as not activity: the
server signs the person out if the session has expired, and otherwise shows the page
again without extending the session. Pages left open in several tabs therefore cannot
keep a session alive. Expiry does not change any saved data.

## Requests at the same time

Several requests, on any application instance, can use one session at once. The session
engine `webcaf.session_store` makes each update, and the timeout's delete, one Valkey
transaction on the session's key (`WATCH`, then `MULTI ... EXEC`). If the stored session
changes while the transaction is being prepared, it is not applied and is tried again
from what is stored now. Four rules follow:

- **A deleted session stays deleted.** Django's cache sessions update a session in two
  steps (check the key exists, then write it), so a request still running could write
  back a session that a sign-out or the timeout had just deleted. Here the late request
  gets `400` and the session stays ended.
- **The inactivity deadline never moves backwards.** A save keeps the later of the stored
  activity time and its own. A request that loaded the session before a renewal, and
  saves after it, cannot write the older time back. This holds for every request, not
  only the ones marked read-only.
- **The timeout ends a session only if the stored copy has timed out.** A request decides
  from the copy it loaded. The delete is refused if the stored session has been active
  since, because another request renewed it in between. The request then carries on with
  the renewed session.
- **A status request does not save an unchanged session.** With
  `SESSION_SAVE_EVERY_REQUEST` every response saves the session it loaded. A status
  request saves only if it changed the session (`webcaf.session.SessionMiddleware`).

## What is kept after an automatic sign-out

The empty session that replaces a timed-out one holds no token. It remembers only that
the sign-out has to be finished and whether the person was staff.

To end the provider session, `/session-expired/` may need the ID token of the session
that timed out. Only that token is kept: access and refresh tokens are discarded when
the session ends. It is stored apart from any session, under a random handle, for one
hour (`PROVIDER_SIGN_OUT_RETENTION` in `webcaf/webcaf/views/session_expired.py`), and is
removed as soon as it is used.

| Sign-in provider | Kept after expiry | If the person returns after an hour |
|---|---|---|
| Internal Access | Nothing. Its sign-out needs no token. | The provider session is still ended. |
| GOV.UK One Login | The ID token | The sign-out page is shown without the provider step. |
| Local and dex | The ID token | The sign-out page is shown without the provider step. |

## Session addresses

| Address | Method | What it does |
|---|---|---|
| `/session/status/` | GET | Says whether the session is active and how many seconds are left. Does not extend the session. |
| `/session/renew/` | POST, with CSRF token | Restarts the timeout for the caller's own session and returns the same answer. |

Active: `200 {"active": true, "remaining_seconds": 900, "warning_seconds": 120}`.
Not active: `401 {"active": false, "reason": "expired"}` or `"signed-out"`.

A Django Admin session is answered as `"signed-out"` and is left untouched. A session
that has been ended by the timeout, but whose automatic sign-out page has not been shown
yet, is answered as `"expired"`. A session still waiting for its 2FA code is not renewed,
and its pages show no warning.

Both act only on the session in the request's own cookie. They return durations, not
clock times, so the browser's clock does not matter. Neither request counts as activity
just by being made, and neither is cached.

## What the browser does

`webcaf/static/webcaf/js/session-timeout.js` is loaded on signed-in main-service pages.

- **Activity.** Clicks, keystrokes, scrolling, touches and form changes in a WebCAF
  page are recognised activity. They are reported with `/session/renew/` at most once
  every quarter of the warning period (30 seconds by default), so the server's
  deadline can be up to that much earlier than the last keystroke. Activity outside
  WebCAF is not seen and does not renew the session. Choosing Sign out, in the header
  or in the warning, is not activity: every sign-out form carries `data-sign-out`, and
  once one is submitted the page sends no more renewals.
- **Warning.** When the warning is due the script first asks `/session/status/`, so the
  warning and its countdown use the server's deadline. It follows the HMRC "Service timeout"
  pattern, because GOV.UK Frontend has no timeout component. While it is open only Stay
  signed in (or Escape) renews the session, so the keyboard can move between Stay signed
  in and Sign out. Sign out in the warning is the same sign-out as the header. The
  warning closes when the server confirms.
- **Expiry.** When the countdown ends the script asks the server again. The server rounds
  the time left up, so the countdown never ends before the server's deadline. If the
  session has expired the browser goes to `/session-expired/`.
- **Other tabs.** Tabs share one session. A tab that opens a page, renews or leaves tells
  the others to ask the server again; they never trust the message itself. The sign-out
  confirmation pages (`/signed-out/` and `/session-expired/`) do the same, so other tabs
  leave signed-in content as soon as the session has ended. A tab whose session was
  signed out elsewhere goes to the sign-out confirmation page.
- **Returning.** When a tab becomes visible again, is restored from the back/forward
  cache, or comes back online, it asks the server for the current state.

UCD agreed the HMRC pattern, its wording and its keyboard behaviour for WebCAF (CS-867 AC4).
