import math

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from webcaf.auth import is_administration_session
from webcaf.session import (
    LAST_ACTIVITY_SESSION_KEY,
    PENDING_SIGN_OUT_SESSION_KEY,
    record_activity,
    seconds_remaining,
    session_has_timed_out,
)
from webcaf.webcaf.views.session_expired import end_timed_out_session


def has_main_service_session(request):
    """A Django Admin session is not a main-service session; its timeout is handled separately (CS-566)."""
    return request.user.is_authenticated and not is_administration_session(request)


def has_finished_signing_in(request):
    """A session still waiting for its 2FA code has not finished signing in, so it is not renewed."""
    return not settings.ENABLED_2FA or request.user.is_verified()


def session_state(request):
    """
    What the browser may know about its own session: whether it is active and, if so,
    how long is left. Durations, not clock times, so the browser's clock does not matter.

    An expired session is ended here, as it is on any other request.
    """
    if not has_main_service_session(request):
        # A session ended by an earlier request still has its automatic sign-out to finish.
        reason = "expired" if PENDING_SIGN_OUT_SESSION_KEY in request.session else "signed-out"
        return JsonResponse({"active": False, "reason": reason}, status=401)
    if session_has_timed_out(request):
        end_timed_out_session(request)
        return JsonResponse({"active": False, "reason": "expired"}, status=401)
    if LAST_ACTIVITY_SESSION_KEY not in request.session:
        # A session from before sign-in started the timeout: start it now.
        record_activity(request)
    return JsonResponse(
        {
            "active": True,
            # Rounded up, so the browser's countdown never reaches zero before the server's.
            "remaining_seconds": math.ceil(seconds_remaining(request)),
            "warning_seconds": settings.USER_IDLE_WARNING,
        }
    )


@never_cache
@require_GET
def session_status(request):
    """
    How long the session has left. Reading it does not extend the session, and an
    unchanged session is not saved back, so it cannot undo a renewal made meanwhile.
    """
    request.session_read_only = True
    return session_state(request)


@never_cache
@require_POST
def session_renew(request):
    """
    Restart the timeout after recognised activity in the browser.
    An expired or ended session is not restarted.
    """
    if has_main_service_session(request) and has_finished_signing_in(request) and not session_has_timed_out(request):
        record_activity(request)
    return session_state(request)
