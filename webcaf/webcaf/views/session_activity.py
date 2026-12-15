import math

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from webcaf.session import record_activity, seconds_remaining, session_has_timed_out


def session_state(request):
    """
    What the browser may know about its own session: whether it is active and, if so,
    how long is left. Durations, not clock times, so the browser's clock does not matter.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"active": False, "reason": "signed-out"}, status=401)
    if session_has_timed_out(request):
        return JsonResponse({"active": False, "reason": "expired"}, status=401)
    return JsonResponse(
        {
            "active": True,
            "remaining_seconds": math.floor(seconds_remaining(request)),
            "warning_seconds": settings.USER_IDLE_WARNING,
        }
    )


@never_cache
@require_GET
def session_status(request):
    """How long the session has left. Reading it does not extend the session."""
    return session_state(request)


@never_cache
@require_POST
def session_renew(request):
    """
    Restart the timeout after recognised activity in the browser.
    An expired or ended session is not restarted.
    """
    if request.user.is_authenticated and not session_has_timed_out(request):
        record_activity(request)
    return session_state(request)
