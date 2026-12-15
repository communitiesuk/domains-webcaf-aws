"""Keep feedback out of error monitoring. Imported by settings, so it must not import models."""

from urllib.parse import urlsplit

FEEDBACK_PATH_PREFIX = "/public/feedback/"


def scrub_feedback_event(event, hint):
    """
    Remove everything that can hold the feedback text or email from a Sentry event.

    For an error on a feedback page that is the submitted form, the query string
    of the address, the local variables of each stack frame (the cleaned form
    values) and the breadcrumbs.
    """
    request = event.get("request") or {}
    address = urlsplit(request.get("url") or "")
    if not address.path.startswith(FEEDBACK_PATH_PREFIX):
        return event

    request.pop("data", None)
    # The form is sent in the body, but an address typed by hand can repeat its fields.
    request.pop("query_string", None)
    request["url"] = address._replace(query="", fragment="").geturl()
    for group in ("exception", "threads"):
        for value in (event.get(group) or {}).get("values") or []:
            for frame in (value.get("stacktrace") or {}).get("frames") or []:
                frame.pop("vars", None)
    event.pop("breadcrumbs", None)
    return event
