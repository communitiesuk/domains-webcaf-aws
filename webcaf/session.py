"""Track authenticated activity and redirect idle sessions to automatic sign-out."""

import logging
import time

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY
from django.shortcuts import redirect
from django.urls import reverse

from webcaf.entra_admin import BACKEND as ENTRA_ADMIN_BACKEND

# Get an instance of the logger
logger = logging.getLogger(__name__)


def session_has_timed_out(request):
    """Check the inactivity limit for the session’s authentication backend."""
    last_activity = request.session.get("last_activity")
    if not last_activity:
        return False
    idle_seconds = time.time() - last_activity
    if request.session.get(BACKEND_SESSION_KEY) == ENTRA_ADMIN_BACKEND:
        return idle_seconds >= settings.ENTRA_ADMIN_IDLE_TIMEOUT
    return idle_seconds > settings.USER_IDLE_TIMEOUT


class CafSessionTimeoutMiddleware:
    """
    Implements session timeout logic based on user inactivity.

    Redirects authenticated users to the session expiration page when their
    backend-specific inactivity limit is reached.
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
