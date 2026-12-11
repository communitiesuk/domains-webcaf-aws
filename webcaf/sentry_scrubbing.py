"""Keep feedback out of error monitoring. Imported by settings, so it must not import models."""

from urllib.parse import urlsplit

FEEDBACK_PATH_PREFIX = "/public/feedback/"


def scrub_feedback_event(event, hint):
    """
    Remove everything that can hold the feedback text or email from a Sentry event.

    For an error on a feedback page that is the submitted form, the local
    variables of each stack frame (the cleaned form values) and the breadcrumbs.
    """
    request = event.get("request") or {}
    if not urlsplit(request.get("url") or "").path.startswith(FEEDBACK_PATH_PREFIX):
        return event

    request.pop("data", None)
    for group in ("exception", "threads"):
        for value in (event.get(group) or {}).get("values") or []:
            for frame in (value.get("stacktrace") or {}).get("frames") or []:
                frame.pop("vars", None)
    event.pop("breadcrumbs", None)
    return event
