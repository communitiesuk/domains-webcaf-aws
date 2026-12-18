"""Filter sensitive data before sending events or spans to Sentry."""

from urllib.parse import urlsplit


def is_entra_callback(url):
    return urlsplit(url).path.rstrip("/").endswith("/admin/entra/callback")


def scrub_sentry_event(event, hint):
    request = event.get("request", {})
    if is_entra_callback(request.get("url", "")):
        # Callback events can carry codes in URLs, breadcrumbs and span data.
        # The application logs the outcome separately without provider details.
        return None
    headers = request.get("headers", {})
    headers.pop("X-Cf-Key", None)
    request["headers"] = headers
    event["request"] = request
    return event


def scrub_sentry_span(span, hint):
    attributes = span.get("attributes", {})
    for name in ("url.path", "url.full"):
        attribute = attributes.get(name, {})
        value = attribute.get("value", "") if isinstance(attribute, dict) else attribute
        if isinstance(value, str) and is_entra_callback(value):
            return None

    attributes.pop("http.request.header.x-cf-key", None)
    return span
