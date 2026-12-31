"""Keep feedback and registration details out of error monitoring. Imported by settings, so it must not import models."""

from contextvars import ContextVar
from urllib.parse import parse_qsl, urlsplit

# Scheduled sends have no request URL. Suppress events and spans in this context;
# the command reports failures through its aggregate summary and exit status.
feedback_retry_active = ContextVar("feedback_retry_active", default=False)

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


REGISTRATION_FIELDS = frozenset({"full_name", "job_title", "decision_comment"})


def has_registration_fields(data):
    if isinstance(data, dict):
        return not REGISTRATION_FIELDS.isdisjoint(data)
    if isinstance(data, str):
        return any(key in REGISTRATION_FIELDS for key, _ in parse_qsl(data, keep_blank_values=True))
    return False


def sensitive_address(address):
    if not isinstance(address, str):
        return False
    url = urlsplit(address)
    return (
        is_feedback_path(url.path)
        or has_registration_fields(url.query)
        or bool({"registration", "register-your-council", "orgregistration"}.intersection(url.path.split("/")))
    )


def is_registration_event(event):
    # Service errors can occur in a claimant request, Django Admin or a task.
    request = event.get("request") or {}
    if any(has_registration_fields(request.get(key)) for key in ("data", "query_string")):
        return True
    if has_registration_fields(event.get("extra")):
        return True
    return any(
        frame.get("module") == "webcaf.webcaf.utils.registration" or has_registration_fields(frame.get("vars"))
        for group in ("exception", "threads")
        for value in (event.get(group) or {}).get("values") or []
        for frame in (value.get("stacktrace") or {}).get("frames") or []
    )


def scrub_feedback_event(event, hint):
    """
    Scrub sensitive feedback and registration events.

    On every page, the query string of a feedback address in the Referer header.
    For an error on a feedback page (including the admin list and detail pages),
    remove submitted data, the query string of the address, the local variables
    of each stack frame, the breadcrumbs, and the text of the error and of any log message,
    which can quote a value. The kind of error and where it was raised are kept.
    """
    if feedback_retry_active.get():
        return None
    request = event.get("request") or {}
    # On any page: the page opened after a feedback page carries its address as the Referer.
    headers = request.get("headers")
    if isinstance(headers, dict):
        for name, value in headers.items():
            if name.lower() == "referer" and sensitive_address(value):
                headers[name] = without_query(value)

    if not sensitive_address(request.get("url")) and not is_registration_event(event):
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
    Remove sensitive query strings from a Sentry trace span.

    Spans are sent apart from error events. The form is sent in the body, which a
    span does not hold, but an address typed by hand can repeat its fields, and the
    next request then carries that address as its Referer.
    """
    if feedback_retry_active.get():
        return None
    attributes = span.get("attributes") or {}
    address = attributes.get("url.full")
    if sensitive_address(address) or any(
        has_registration_fields(attributes.get(key)) for key in ("http.query", "url.query")
    ):
        if isinstance(address, str):
            attributes["url.full"] = without_query(address)
        for key in ("http.query", "url.query"):
            attributes.pop(key, None)

    referer = attributes.get("http.request.header.referer")
    values = referer if isinstance(referer, list) else [referer]
    if any(sensitive_address(value) for value in values):
        cleaned = [without_query(value) if isinstance(value, str) else value for value in values]
        attributes["http.request.header.referer"] = cleaned if isinstance(referer, list) else cleaned[0]
    return span
