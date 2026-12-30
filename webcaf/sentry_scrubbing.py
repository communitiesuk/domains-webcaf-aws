"""Keep feedback out of error monitoring. Imported by settings, so it must not import models."""

from urllib.parse import urlsplit

FEEDBACK_PATH_PREFIX = "/public/feedback/"
ADMIN_FEEDBACK_PATH_PREFIX = "/admin/webcaf/feedback/"
REMOVED = "[removed]"


def is_feedback_path(path: str) -> bool:
    # Without its last slash the address is still the form: Django redirects it, or raises with DEBUG on.
    return any(
        path.startswith(prefix) or path == prefix.rstrip("/")
        for prefix in (FEEDBACK_PATH_PREFIX, ADMIN_FEEDBACK_PATH_PREFIX)
    )


def without_query(address: str) -> str:
    return urlsplit(address)._replace(query="", fragment="").geturl()


def is_registration_event(event):
    # Service errors can occur in a claimant request, Django Admin or a task.
    data = (event.get("request") or {}).get("data")
    if isinstance(data, dict) and {"full_name", "job_title", "decision_comment"}.intersection(data):
        return True
    return any(
        frame.get("module") == "webcaf.webcaf.utils.registration"
        for group in ("exception", "threads")
        for value in (event.get(group) or {}).get("values") or []
        for frame in (value.get("stacktrace") or {}).get("frames") or []
    )


def scrub_feedback_event(event, hint):
    """
    Remove everything that can hold the feedback text or email from a Sentry event.

    On every page, the query string of a feedback address in the Referer header.
    For an error on a feedback page (including the admin list and detail pages),
    remove submitted data, the query string of the address, the local variables
    of each stack frame, the breadcrumbs, and the text of the error and of any log message,
    which can quote a value. The kind of error and where it was raised are kept.
    """
    request = event.get("request") or {}
    # On any page: the page opened after a feedback page carries its address as the Referer.
    headers = request.get("headers")
    if isinstance(headers, dict):
        for name, value in headers.items():
            if name.lower() == "referer" and isinstance(value, str) and is_feedback_path(urlsplit(value).path):
                headers[name] = without_query(value)

    address = urlsplit(request.get("url") or "")
    if not is_feedback_path(address.path) and not is_registration_event(event):
        return event

    request.pop("data", None)
    # The form is sent in the body, but an address typed by hand can repeat its fields.
    request.pop("query_string", None)
    request["url"] = without_query(request.get("url") or "")
    for group in ("exception", "threads"):
        for value in (event.get(group) or {}).get("values") or []:
            if "value" in value:
                value["value"] = REMOVED
            for frame in (value.get("stacktrace") or {}).get("frames") or []:
                frame.pop("vars", None)
    for key in ("breadcrumbs", "logentry", "message", "extra"):
        event.pop(key, None)
    return event


def scrub_feedback_span(span):
    """
    Remove the query string of a feedback page address from a Sentry trace span.

    Spans are sent apart from error events. The form is sent in the body, which a
    span does not hold, but an address typed by hand can repeat its fields, and the
    next request then carries that address as its Referer.
    """
    attributes = span.get("attributes") or {}
    address = attributes.get("url.full")
    if isinstance(address, str) and is_feedback_path(urlsplit(address).path):
        attributes["url.full"] = without_query(address)
        for key in ("http.query", "url.query"):
            attributes.pop(key, None)

    referer = attributes.get("http.request.header.referer")
    values = referer if isinstance(referer, list) else [referer]
    if any(isinstance(value, str) and is_feedback_path(urlsplit(value).path) for value in values):
        cleaned = [without_query(value) if isinstance(value, str) else value for value in values]
        attributes["http.request.header.referer"] = cleaned if isinstance(referer, list) else cleaned[0]
    return span
