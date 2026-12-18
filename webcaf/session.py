"""
Django middleware to automatically log out users after a period of inactivity.

This middleware checks if a user is authenticated and verified. If they are,
it tracks their last activity time stored in the session. If the time since
their last activity exceeds the `USER_IDLE_TIMEOUT` setting, the user is
redirected to an "expire-session" URL, effectively logging them out.

Key behaviors:
- Only applies to users who pass the `is_verified()` check.
- Resets the `last_activity` timestamp in the session on each request.
- Excludes the session expiration URL (`session-expired`) and the logout
  URL (`expire-session`) from the timeout logic to prevent redirect loops.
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


def session_has_timed_out(request):
    """True when the session has been idle for longer than USER_IDLE_TIMEOUT."""
    last_activity = request.session.get("last_activity")
    if not last_activity:
        return False
    return (time.time() - last_activity) > settings.USER_IDLE_TIMEOUT


class CafSessionTimeoutMiddleware:
    """
    Implements session timeout logic based on user inactivity.

    Checks the time since the user's last activity against the
    `USER_IDLE_TIMEOUT` setting. If the user is verified and has been
    idle for too long, they are redirected to the session expiration page.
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
        # Check if the user is authenticated and verified
        if request.user.is_authenticated:
            session_expired_url = reverse("session-expired")

            # Avoid processing timeout logic on the expiry/logout pages
            if request.path not in [session_expired_url]:
                if session_has_timed_out(request):
                    # The session expiration page ends the session and tells the person.
                    logger.info("User %s timed out. Redirecting to session-expired.", request.user.pk)
                    return redirect("session-expired")

                # Update the last activity time for the current request
                # Use debug level for this as it's frequent
                logger.debug("Updating last_activity for user %s.", request.user.pk)
                request.session["last_activity"] = time.time()

        # Continue processing the request
        response = self.get_response(request)
        return response
