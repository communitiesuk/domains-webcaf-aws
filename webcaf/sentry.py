"""Filter sensitive data before sending events or transactions to Sentry."""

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
