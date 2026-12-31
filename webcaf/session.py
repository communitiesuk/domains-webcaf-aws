"""
Inactivity timeout for signed-in sessions. The server decides; the browser only reports.

The session stores the time of the last recognised activity. A session is expired once
it has been idle for the timeout: `USER_IDLE_TIMEOUT` for the main service,
`ADMIN_IDLE_TIMEOUT` for Django Admin staff, whose sessions are handled separately.

Key behaviours:
- A request for a page or a form is recognised activity and restarts the timeout.
- `session-status` only reads the session, so a browser can ask how long is left
  without extending it. `session-renew` restarts the timeout itself, after the CSRF check.
- Signing in starts the timeout, so a session never goes without a deadline.
- Requests that are not someone using WebCAF do not restart it: HEAD and OPTIONS
  requests, browser prefetches, a missing page (404), a refused request (403, 405), and
  the automatic reload of a page without JavaScript, which is marked with
  `NO_SCRIPT_RELOAD_PARAMETER`.
- An expired session is never restarted. The first request made with it ends it:
  the session is deleted from the store and the browser is sent to `session-expired`.
- Requests for one session can overlap. The session store (`webcaf.session_store`) keeps
  the later activity time when two saves cross, and ends a session only if the stored
  copy has timed out, so a renewal on another instance is never undone or ignored.
- Applies to every page, including the start page (`/`), so someone who
  returns after the timeout always sees the automatic sign-out page, whichever
  request ended the session.
"""

import logging
import time

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY
from django.contrib.sessions.middleware import SessionMiddleware as DjangoSessionMiddleware
from django.core.cache import caches
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse
from django.views import defaults

from webcaf.entra_admin import BACKEND as ENTRA_ADMIN_BACKEND
from webcaf.session_store import LAST_ACTIVITY_SESSION_KEY

# Get an instance of the logger
logger = logging.getLogger(__name__)

# Set when a timed-out session is ended, in the empty session that replaces it, until
# the automatic sign-out page has been shown and the provider session ended.
PENDING_SIGN_OUT_SESSION_KEY = "timed_out_sign_out"
# Added to the address a page without JavaScript reloads itself at. That reload checks
# the session but is not activity, so pages left open in several tabs cannot keep it alive.
NO_SCRIPT_RELOAD_PARAMETER = "idle-check"
# These requests are not someone using WebCAF.
NOT_ACTIVITY_METHODS = ("HEAD", "OPTIONS")
# Nor is a request that is refused (no CSRF token, no permission, wrong method) or whose page does not exist.
NOT_ACTIVITY_STATUSES = (403, 404, 405)
ACTIVITY_BEFORE_ATTRIBUTE = "_activity_before_this_request"
# How long requests still carrying the cookie of a timed-out session are told it timed out.
# Only requests already on their way need it: the browser has the replacement cookie as
# soon as the first answer arrives. After this an old cookie is simply not signed in.
ENDED_SESSION_REMEMBERED_FOR = 60


def idle_timeout(request):
    """The inactivity timeout, in seconds, that applies to the signed-in person."""
    if request.session.get(BACKEND_SESSION_KEY) == ENTRA_ADMIN_BACKEND:
        return settings.ENTRA_ADMIN_IDLE_TIMEOUT
    return settings.ADMIN_IDLE_TIMEOUT if request.user.is_staff else settings.USER_IDLE_TIMEOUT


def seconds_remaining(request):
    """Seconds until the session expires. Zero or less means it has expired."""
    timeout = idle_timeout(request)
    last_activity = request.session.get(LAST_ACTIVITY_SESSION_KEY)
    if not last_activity:
        return timeout
    return timeout - (time.time() - last_activity)


def session_has_timed_out(request):
    """True when the session has been idle for the timeout or longer."""
    return seconds_remaining(request) <= 0


def record_activity(request):
    """
    Restart the timeout. Only call this for a session that has not timed out.
    The session store keeps the later of this time and the stored one, so a request
    that finishes late cannot move the deadline back.
    """
    request.session[LAST_ACTIVITY_SESSION_KEY] = time.time()


def end_if_timed_out(request):
    """
    Whether this request's session has timed out. If it has, it is deleted from the store.

    The request decides from the copy it loaded, but the store deletes only if what is
    stored has timed out too, in one step. If another request, on any instance, renewed the
    session in between, it is not ended: this request carries on with the renewed session.
    """
    if not session_has_timed_out(request):
        return False
    delete_if_idle = getattr(request.session, "delete_if_idle_since", None)
    if delete_if_idle is None or delete_if_idle(time.time() - idle_timeout(request)):
        return True
    request.session.reload()
    return False


def start_timeout_at_sign_in(sender, request, user, **kwargs):
    """
    Signing in starts the timeout, so the session has a deadline before its first page.
    An automatic sign-out still waiting to finish belonged to the session before it.
    """
    if request is not None and hasattr(request, "session"):
        pending = request.session.pop(PENDING_SIGN_OUT_SESSION_KEY, None)
        if pending and pending.get("provider_sign_out"):
            # Imported here because the view module imports this one.
            from webcaf.webcaf.views.session_expired import take_for_provider_sign_out

            # The sign-out it was kept for will not be finished now, so do not keep it.
            take_for_provider_sign_out(pending["provider_sign_out"])
        record_activity(request)


def is_prefetch(request):
    """A page the browser loads in case it is wanted, before anyone has asked for it."""
    purpose = request.headers.get("Sec-Purpose", "") or request.headers.get("Purpose", "")
    return "prefetch" in purpose.lower() or "prerender" in purpose.lower()


def is_recognised_activity(request):
    """Whether this request, if it succeeds, is someone using WebCAF."""
    if request.method in NOT_ACTIVITY_METHODS or is_prefetch(request):
        return False
    # The marker is for the reload itself. A form on a reloaded page posts to the same
    # address, marker included, and submitting it is someone using WebCAF.
    return request.method != "GET" or NO_SCRIPT_RELOAD_PARAMETER not in request.GET


def undo_activity(request):
    """
    Put the activity time back to what it was before this request, because the request
    turned out not to be someone using WebCAF: it was refused or the page does not exist.
    Safe to call more than once, and does nothing for a request that recorded no activity.
    """
    if not hasattr(request, ACTIVITY_BEFORE_ATTRIBUTE):
        return
    previous = getattr(request, ACTIVITY_BEFORE_ATTRIBUTE)
    delattr(request, ACTIVITY_BEFORE_ATTRIBUTE)
    # The view may have signed the person out, and then there is nothing to put back.
    if not request.user.is_authenticated:
        return
    if previous is None:
        request.session.pop(LAST_ACTIVITY_SESSION_KEY, None)
    else:
        request.session[LAST_ACTIVITY_SESSION_KEY] = previous


def page_not_found(request, exception):
    """'Page not found', which is not activity. Undone before the page is made, so it shows the true time left."""
    undo_activity(request)
    return defaults.page_not_found(request, exception)


def permission_denied(request, exception):
    """A refused page, which is not activity. Undone before the page is made, so it shows the true time left."""
    undo_activity(request)
    return defaults.permission_denied(request, exception)


def is_navigation(request):
    """
    Whether the browser is opening a page for someone to look at, as far as the request
    says. Images, icons, scripts and prefetches say they are something else; a request
    that does not say (an older browser) is taken to be a page.
    """
    if request.method != "GET" or is_prefetch(request):
        return False
    if request.headers.get("Sec-Fetch-Dest", "document") != "document":
        return False
    try:
        resolve(request.path_info)
    except Resolver404:
        return False
    return True


def ended_session_cache_key(session_key):
    return f"timed-out-session:{session_key}"


def remember_ended_session(session_key, pending):
    """
    Remember, under the key of a session the timeout has just ended, what its replacement
    was told. Other requests still carrying the old cookie (another tab, an overlapping
    request) then get the same answer, instead of looking like someone who never signed in.
    Holds no token.
    """
    if session_key:
        caches[settings.SESSION_CACHE_ALIAS].set(
            ended_session_cache_key(session_key), pending, timeout=ENDED_SESSION_REMEMBERED_FOR
        )


def adopt_ended_session(request):
    """
    A request whose cookie names a session the timeout has ended is given the unfinished
    automatic sign-out of that session. Without this its response would delete the cookie
    of the replacement session, and the provider session would never be ended.
    """
    cookie = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    if not cookie or request.user.is_authenticated or request.session.session_key is not None:
        return
    pending = caches[settings.SESSION_CACHE_ALIAS].get(ended_session_cache_key(cookie))
    if pending and time.time() - pending["at"] < ENDED_SESSION_REMEMBERED_FOR:
        request.session[PENDING_SIGN_OUT_SESSION_KEY] = pending


class CafSessionTimeoutMiddleware:
    """
    Refuses requests made with an expired session and records activity on the rest.

    If the signed-in person has been idle for the timeout, they are redirected to
    the session expiration page. Otherwise the request restarts the timeout.
    """

    def __init__(self, get_response):
        """
        Initializes the middleware.

        Args:
            get_response: The next middleware or view in the Django chain.
        """
        self.get_response = get_response

    def __call__(self, request):
        """
        Processes the request to check for session timeout.

        Args:
            request: The HttpRequest object.

        Returns:
            The HttpResponse object.
        """
        # These three end an expired session themselves. The status and renew views
        # answer in JSON, and neither is activity just by being requested.
        handled_by_view = (reverse("session-expired"), reverse("session-status"), reverse("session-renew"))
        adopt_ended_session(request)

        if request.user.is_authenticated and request.path not in handled_by_view:
            if end_if_timed_out(request):
                # Imported here because the view module imports this one.
                from webcaf.webcaf.views.session_expired import end_timed_out_session

                # End the session now, so it is gone even if the browser never follows
                # the redirect. The session expiration page then tells the person.
                end_timed_out_session(request)
                return redirect("session-expired")

            if is_recognised_activity(request):
                return self.respond_as_activity(request)

        elif (
            not request.user.is_authenticated
            and request.path not in handled_by_view
            and not request.path.startswith((settings.STATIC_URL, "/static/"))
            and PENDING_SIGN_OUT_SESSION_KEY in request.session
            and is_navigation(request)
        ):
            # The session was ended by a request whose answer was not followed, such as a
            # background status request. Finish the automatic sign-out before anything else.
            # Only a page someone opens does this: an icon, a prefetch or an address that
            # does not exist must not use up the sign-out page before the person sees it.
            return redirect("session-expired")

        return self.get_response(request)

    def respond_as_activity(self, request):
        """Restart the timeout, then put it back if the request is refused or the page does not exist."""
        setattr(request, ACTIVITY_BEFORE_ATTRIBUTE, request.session.get(LAST_ACTIVITY_SESSION_KEY))
        # Use debug level for this as it's frequent
        logger.debug("Updating last_activity for user %s.", request.user.pk)
        record_activity(request)

        response = self.get_response(request)

        # A missing page (a favicon, a mistyped address) or a refused request (no CSRF token,
        # no permission, wrong method) is not someone using WebCAF. The error pages have
        # already put the time back before they were made; this covers the rest.
        if response.status_code in NOT_ACTIVITY_STATUSES:
            undo_activity(request)
        return response


class SessionMiddleware(DjangoSessionMiddleware):
    """
    Django's session middleware, except that a request marked `session_read_only`
    does not save a session it did not change.

    With `SESSION_SAVE_EVERY_REQUEST` every response saves the session it loaded. A
    status request that overlaps a renewal would then write back the older activity time.
    """

    def process_response(self, request, response):
        if getattr(request, "session_read_only", False) and not request.session.modified:
            return response
        return super().process_response(request, response)
