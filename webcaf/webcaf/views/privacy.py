from urllib.parse import unquote, urlsplit, urlunsplit

from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import TemplateView


class PrivacyNoticeView(TemplateView):
    template_name = "privacy.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["back_url"] = self.get_back_url()
        return context

    def get_back_url(self):
        fallback = reverse("index")
        referrer = self.request.headers.get("Referer", "").strip()
        if not url_has_allowed_host_and_scheme(referrer, allowed_hosts={self.request.get_host()}):
            return fallback

        previous_page = urlsplit(referrer)
        if previous_page.scheme != self.request.scheme or not previous_page.netloc:
            return fallback

        path = previous_page.path or "/"
        if unquote(path).rstrip("/") == self.request.path.rstrip("/"):
            return fallback

        back_url = urlunsplit(("", "", path, previous_page.query, ""))
        # Removing the origin must still leave a URL that the browser treats as local.
        if not url_has_allowed_host_and_scheme(back_url, allowed_hosts=set()):
            return fallback
        return back_url
