from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import TemplateView


class AccessibilityStatementView(TemplateView):
    template_name = "accessibility.html"

    def get(self, request, *args, **kwargs):
        if settings.FOOTER_ACCESSIBILITY_STATEMENT_ENABLED:
            self.template_name = "accessibility_statement.html"
            kwargs["back_url"] = self.get_back_url()
        return super().get(request, *args, **kwargs)

    def get_back_url(self):
        fallback = reverse("index")
        referrer = self.request.headers.get("Referer", "").strip()
        if not url_has_allowed_host_and_scheme(referrer, allowed_hosts={self.request.get_host()}):
            return fallback

        previous_page = urlsplit(referrer)
        if previous_page.scheme != self.request.scheme:
            return fallback

        path = previous_page.path or "/"
        if path.rstrip("/") == self.request.path.rstrip("/"):
            return fallback

        back_url = urlunsplit(("", "", path, previous_page.query, ""))
        # Removing the origin can leave a URL that a browser treats as external.
        if not url_has_allowed_host_and_scheme(back_url, allowed_hosts=set()):
            return fallback
        return back_url
