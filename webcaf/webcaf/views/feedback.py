import io
import logging
from functools import lru_cache
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.handlers.base import BaseHandler
from django.core.handlers.wsgi import WSGIRequest
from django.db import DatabaseError, transaction
from django.http import HttpRequest
from django.shortcuts import redirect, render
from django.urls import Resolver404, resolve, reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.generic import FormView, TemplateView

from webcaf.webcaf.forms.feedback import FeedbackForm
from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, send_notify_email
from webcaf.webcaf.utils.feedback_limits import submission_allowed

# Nothing logged here may contain the feedback text or the email address.
logger = logging.getLogger(__name__)

# Set once feedback is saved, so the confirmation page cannot be opened on its own.
SENT_SESSION_KEY = "feedback_sent"
# The WebCAF page the form was opened from, for Back to the service.
RETURN_SESSION_KEY = "feedback_return_url"


def referring_page(request: HttpRequest) -> str | None:
    """
    The WebCAF page the person came from, as a path, or None.

    The Referer header is set by the browser and can hold any address, so it is
    used only when it is a page of this site that exists.
    """
    referrer = request.META.get("HTTP_REFERER", "")
    if not referrer.startswith(("http://", "https://")):
        return None
    if not url_has_allowed_host_and_scheme(
        referrer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return None
    parts = urlsplit(referrer)
    # A path such as //example.com would leave the site when used as a link.
    if not url_has_allowed_host_and_scheme(parts.path, allowed_hosts=None):
        return None
    try:
        resolve(parts.path)
    except Resolver404:
        return None
    return f"{parts.path}?{parts.query}" if parts.query else parts.path


@lru_cache(maxsize=1)
def _page_handler() -> BaseHandler:
    handler = BaseHandler()
    handler.load_middleware()
    return handler


def page_is_open(request: HttpRequest, page: str) -> bool:
    """
    Whether the person can open this WebCAF page now.

    The page is requested inside the server with the person's own cookies, so the
    sign-in, two-factor and permission checks that would meet them are the ones
    that answer. Anything but the page itself (not found, forbidden, a redirect,
    an error) counts as not open.
    """
    parts = urlsplit(page)
    environ = {
        **request.META,
        "REQUEST_METHOD": "GET",
        "PATH_INFO": parts.path,
        "QUERY_STRING": parts.query,
        "CONTENT_LENGTH": "0",
        "CONTENT_TYPE": "",
        "wsgi.input": io.BytesIO(),
    }
    try:
        return _page_handler().get_response(WSGIRequest(environ)).status_code == 200
    except Exception as error:
        logger.warning("Feedback return page could not be checked (%s)", type(error).__name__)
        return False


def notify_support_mailbox(feedback: Feedback, request: HttpRequest) -> None:
    """Email saved feedback to the support mailbox. A failure never reaches the person."""
    template_id = settings.NOTIFY_FEEDBACK_TEMPLATE_ID
    mailbox = settings.FEEDBACK_NOTIFY_EMAIL
    if not template_id or not mailbox:
        logger.info("Feedback %s saved; no email sent because the template or mailbox is not set", feedback.pk)
        return

    personalisation = {
        "feedback": feedback.text,
        "reply_email": feedback.email or "Not given",
        "submitter": "Signed in" if request.user.is_authenticated else "Not signed in",
        "submitted_at": feedback.created_at.astimezone(ZoneInfo("Europe/London")).strftime("%d %B %Y at %H:%M"),
    }
    try:
        # No retries: a retry waits inside the person's request (open point 3).
        send_notify_email([mailbox], personalisation, template_id, max_retries=0)
        Feedback.objects.filter(pk=feedback.pk).update(notified_at=timezone.now())
    except Exception as error:
        reason = ", ".join(error.categories) if isinstance(error, NotifyError) else type(error).__name__
        logger.error("Feedback %s saved but its email to the support mailbox failed (%s)", feedback.pk, reason)


@method_decorator(never_cache, name="dispatch")
class FeedbackView(FormView):
    """Give feedback page. Public: people with sign-in problems can report them."""

    template_name = "feedback/form.html"
    form_class = FeedbackForm
    success_url = reverse_lazy("feedback-sent")

    def get(self, request, *args, **kwargs):
        # Opening the form again closes the confirmation page of an earlier submission.
        request.session.pop(SENT_SESSION_KEY, None)
        page = referring_page(request)
        if page is None:
            request.session.pop(RETURN_SESSION_KEY, None)
        elif not page.startswith(reverse("feedback")):
            # Reloading the form or coming back from the confirmation keeps the first page.
            request.session[RETURN_SESSION_KEY] = page
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["max_length"] = Feedback.MAX_LENGTH
        return context

    def form_valid(self, form):
        if form.cleaned_data["contact_reference"]:
            # Automated: show the confirmation so the sender learns nothing, and keep nothing.
            logger.info("Feedback discarded: the hidden field was filled in")
            self.request.session[SENT_SESSION_KEY] = True
            return super().form_valid(form)
        if not submission_allowed(self.request):
            logger.warning("Feedback refused: the rate limit was reached")
            return render(self.request, "feedback/too-many.html", status=429)

        try:
            with transaction.atomic():
                feedback = Feedback.objects.create(
                    text=form.cleaned_data["feedback"],
                    email=form.cleaned_data["email"],
                )
        except DatabaseError as error:
            # Handled here, not raised: an unhandled error would carry the form to Sentry.
            logger.error("Feedback could not be saved (%s)", type(error).__name__)
            return render(self.request, "500.html", status=500)

        # Saved first, so receipt does not depend on Notify.
        self.request.session[SENT_SESSION_KEY] = True
        notify_support_mailbox(feedback, self.request)
        return super().form_valid(form)


@method_decorator(never_cache, name="dispatch")
class FeedbackSentView(TemplateView):
    """Confirmation page, shown only after feedback has been saved."""

    template_name = "feedback/confirmation.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.session.get(SENT_SESSION_KEY):
            return redirect("feedback")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["back_url"] = self.back_url()
        return context

    def back_url(self) -> str:
        """
        The page the form was opened from when signed in; the start page when signed out.

        A page that has gone, or that the person may no longer open, gives the dashboard.
        """
        if not self.request.user.is_authenticated:
            return reverse("index")
        page = self.request.session.get(RETURN_SESSION_KEY)
        if page and page_is_open(self.request, page):
            return page
        return reverse("my-account")
