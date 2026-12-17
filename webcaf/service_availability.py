from django.conf import settings
from django.http import HttpResponse, HttpResponseNotAllowed
from django.template.loader import render_to_string
from django.utils.cache import add_never_cache_headers

from webcaf.context_processors import phase_banner_context

HEALTH_CHECK_PATH = "/health/"


class OutageResponse(HttpResponse):
    """An outage page that has already been rendered."""


def _render_outage(request, template, **context):
    # Pass the nonce without exposing the request or running its context processors.
    nonce = str(getattr(request, "csp_nonce", ""))
    return render_to_string(
        template, {**phase_banner_context(), "outage_csp_nonce": nonce, "outage_copy": settings.OUTAGE_COPY, **context}
    )


def _outage_response(request, status, template, **context):
    response = OutageResponse(_render_outage(request, template, **context), status=status)
    add_never_cache_headers(response)
    return response


def server_error(request):
    return _outage_response(request, 500, "500.html")


def service_availability(get_response):
    def middleware(request):
        # The load balancer's liveness check must work before sessions in either mode.
        if request.path_info == HEALTH_CHECK_PATH:
            if request.method not in ("GET", "HEAD"):
                return HttpResponseNotAllowed(("GET", "HEAD"))
            response = HttpResponse("OK", content_type="text/plain")
            add_never_cache_headers(response)
            return response

        if settings.MAINTENANCE_MODE:
            return _outage_response(
                request,
                503,
                "503.html",
                maintenance_message=settings.MAINTENANCE_MESSAGE,
                return_at=settings.MAINTENANCE_RETURN_AT,
            )

        response = get_response(request)
        if response.status_code in (500, 503) and not isinstance(response, OutageResponse):
            content = _render_outage(request, "500.html")
            response["Content-Type"] = "text/html; charset=utf-8"
            response.headers.pop("Content-Length", None)
            response.headers.pop("Content-Encoding", None)
            if response.streaming:
                response.streaming_content = (content,)
            else:
                response.content = content
            add_never_cache_headers(response)
        return response

    return middleware
