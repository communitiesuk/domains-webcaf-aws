"""
Inactivity timeout for signed-in sessions. The server decides; the browser only reports.

The session stores the time of the last recognised activity. A session is expired once
it has been idle for the timeout: `USER_IDLE_TIMEOUT` for the main service,
`ADMIN_IDLE_TIMEOUT` for Django Admin staff, whose sessions are handled separately.

Key behaviours:
- A request for a page or a form is recognised activity and restarts the timeout.
- `session-status` only reads the session, so a browser can ask how long is left
  without extending it. `session-renew` restarts the timeout itself, after the CSRF check.
- An expired session is never restarted. The first request made with it ends it:
  the session is deleted from the store and the browser is sent to `session-expired`.
- Applies to every page, including the start page (`/`), so someone who
  returns after the timeout always sees the automatic sign-out page.
"""

import logging
import time

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse

# Get an instance of the logger
logger = logging.getLogger(__name__)

LAST_ACTIVITY_SESSION_KEY = "last_activity"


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
    """Restart the timeout. Only call this for a session that has not timed out."""
    request.session[LAST_ACTIVITY_SESSION_KEY] = time.time()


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
        if request.user.is_authenticated:
            # These three end an expired session themselves. The status and renew views
            # answer in JSON, and neither is activity just by being requested.
            handled_by_view = (reverse("session-expired"), reverse("session-status"), reverse("session-renew"))

            if request.path not in handled_by_view:
                if session_has_timed_out(request):
                    # Imported here because the view module imports this one.
                    from webcaf.webcaf.views.session_expired import end_timed_out_session

                    # End the session now, so it is gone even if the browser never follows
                    # the redirect. The session expiration page then tells the person.
                    logger.info("User %s timed out. Ending the session.", request.user.pk)
                    end_timed_out_session(request)
                    return redirect("session-expired")

                # Use debug level for this as it's frequent
                logger.debug("Updating last_activity for user %s.", request.user.pk)
                record_activity(request)

        # Continue processing the request
        response = self.get_response(request)
        return response
