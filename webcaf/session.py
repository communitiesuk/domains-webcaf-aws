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
  requests, browser prefetches, a missing page (404), and the automatic reload of a
  page without JavaScript, which is marked with `NO_SCRIPT_RELOAD_PARAMETER`.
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
from django.contrib.sessions.middleware import SessionMiddleware as DjangoSessionMiddleware
from django.shortcuts import redirect
from django.urls import reverse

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


def idle_timeout(request):
    """The inactivity timeout, in seconds, that applies to the signed-in person."""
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
        request.session.pop(PENDING_SIGN_OUT_SESSION_KEY, None)
        record_activity(request)


def is_prefetch(request):
    """A page the browser loads in case it is wanted, before anyone has asked for it."""
    purpose = request.headers.get("Sec-Purpose", "") or request.headers.get("Purpose", "")
    return "prefetch" in purpose.lower() or "prerender" in purpose.lower()


def is_recognised_activity(request):
    """Whether this request, if it succeeds, is someone using WebCAF."""
    if request.method in NOT_ACTIVITY_METHODS or is_prefetch(request):
        return False
    return NO_SCRIPT_RELOAD_PARAMETER not in request.GET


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

        if request.user.is_authenticated and request.path not in handled_by_view:
            if end_if_timed_out(request):
                # Imported here because the view module imports this one.
                from webcaf.webcaf.views.session_expired import end_timed_out_session

                # End the session now, so it is gone even if the browser never follows
                # the redirect. The session expiration page then tells the person.
                logger.info("User %s timed out. Ending the session.", request.user.pk)
                end_timed_out_session(request)
                return redirect("session-expired")

            if is_recognised_activity(request):
                return self.respond_as_activity(request)

        elif (
            not request.user.is_authenticated
            and request.method == "GET"
            and request.path not in handled_by_view
            and not request.path.startswith((settings.STATIC_URL, "/static/"))
            and PENDING_SIGN_OUT_SESSION_KEY in request.session
        ):
            # The session was ended by a request whose answer was not followed, such as a
            # background status request. Finish the automatic sign-out before anything else.
            return redirect("session-expired")

        return self.get_response(request)

    def respond_as_activity(self, request):
        """Restart the timeout, then put it back if the page turns out not to exist."""
        previous = request.session.get(LAST_ACTIVITY_SESSION_KEY)
        # Use debug level for this as it's frequent
        logger.debug("Updating last_activity for user %s.", request.user.pk)
        record_activity(request)

        response = self.get_response(request)

        # A missing page (a favicon, a mistyped address, an address without its final
        # slash) is not someone using WebCAF. The view may also have signed them out.
        if response.status_code == 404 and request.user.is_authenticated:
            if previous is None:
                request.session.pop(LAST_ACTIVITY_SESSION_KEY, None)
            else:
                request.session[LAST_ACTIVITY_SESSION_KEY] = previous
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
