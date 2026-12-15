from urllib.parse import unquote, urlsplit, urlunsplit

from django.conf import settings
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import TemplateView


class PrivacyNoticeView(TemplateView):
    template_name = "privacy.html"

    def get(self, request, *args, **kwargs):
        if settings.FOOTER_PRIVACY_NOTICE_ENABLED:
            self.template_name = "privacy_notice.html"
            kwargs["back_url"] = self.get_back_url()
        return super().get(request, *args, **kwargs)

    def get_back_url(self):
        fallback = reverse("my-account" if self.request.user.is_authenticated else "index")
        referrer = self.request.headers.get("Referer", "").strip()
        if not url_has_allowed_host_and_scheme(referrer, allowed_hosts={self.request.get_host()}):
            return fallback

        previous_page = urlsplit(referrer)
        if previous_page.scheme != self.request.scheme or not previous_page.netloc:
            return fallback

        path = previous_page.path or "/"
        # The old policy URL redirects here, so it is also a self-reference.
        notice_paths = {self.request.path.rstrip("/"), reverse("data-usage-policy").rstrip("/")}
        if unquote(path).rstrip("/") in notice_paths:
            return fallback

        back_url = urlunsplit(("", "", path, previous_page.query, ""))
        # Removing the origin must still leave a URL that the browser treats as local.
        if not url_has_allowed_host_and_scheme(back_url, allowed_hosts=set()):
            return fallback
        return back_url
