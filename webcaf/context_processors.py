import math
import os

from django.conf import settings

from webcaf.session import NO_SCRIPT_RELOAD_PARAMETER, seconds_remaining
from webcaf.webcaf.utils.cookies import get_analytics_preference, get_google_analytics_config


def variable_page_content(request):
    """
    Provide environment-dependent values for rendering pages
    (e.g. header text for the phase banner)
    :param request: current HTTP request
    :return:
    """
    phase = os.getenv("ENVIRONMENT")
    if phase not in ["prod", "staging"]:
        context = {
            "PHASE_CLASS": "govuk-tag--pink",
            "PHASE_HEADER": "Prototype",
            "PHASE_CONTENT": "This is not a full service. It is not production code and you might experience problems.",
        }
    else:
        context = {
            "PHASE_CLASS": "",
            "PHASE_HEADER": "Beta",
            "PHASE_CONTENT": "This is a new service. Your <a class='govuk-link' href='https://forms.office.com/e/34eLTYNqnL' target='_blank' rel='noreferrer noopener'>feedback</a> will help us improve it.",
        }

    context["GOOGLE_ANALYTICS_ID"], context["GOOGLE_ANALYTICS_TYPE"] = get_google_analytics_config()

    resolver_match = getattr(request, "resolver_match", None)
    context["GOOGLE_ANALYTICS_PAGE_ID"] = getattr(resolver_match, "view_name", "") or "unmapped-page"
    context["analytics_cookie_preference"] = get_analytics_preference(getattr(request, "COOKIES", {}))
    context["show_cookie_banner"] = (
        request is not None
        and bool(context["GOOGLE_ANALYTICS_ID"])
        and context["analytics_cookie_preference"] is None
        and getattr(resolver_match, "view_name", "") != "cookies"
    )

    return context


def session_timeout(request):
    """
    What a main-service page needs to warn a signed-in person before the inactivity
    timeout. Empty for signed-out people, for staff, who use Django Admin, and for a
    session still waiting for its 2FA code, which is not renewed.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or user.is_staff:
        return {}
    if settings.ENABLED_2FA and not user.is_verified():
        return {}
    warning = settings.USER_IDLE_WARNING
    remaining = max(0, math.ceil(seconds_remaining(request)))
    # Without JavaScript the page reloads just after the session would expire. The reload
    # is marked so that it is not counted as activity: several tabs cannot keep it alive.
    reload_query = request.GET.copy()
    reload_query[NO_SCRIPT_RELOAD_PARAMETER] = "1"
    return {
        "SESSION_TIMEOUT": {
            "remaining_seconds": remaining,
            "warning_seconds": warning,
            # Activity in the browser is reported at most this often.
            "renew_interval_seconds": max(1, min(60, warning // 4)),
            "reload_seconds": remaining + 2,
            "reload_url": f"{request.path}?{reload_query.urlencode()}",
        }
    }
