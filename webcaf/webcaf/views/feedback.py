import logging
import time
from urllib.parse import urlsplit

from django.db import Error as AnyDatabaseError
from django.db import transaction
from django.http import HttpRequest
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import FormView, TemplateView

from webcaf.auth import is_administration_session
from webcaf.middleware import FEEDBACK_RETURNING_SESSION_KEY
from webcaf.service_availability import server_error
from webcaf.webcaf.feedback_notifications import initial_notification_fields, send_claimed_notification
from webcaf.webcaf.forms.feedback import FeedbackForm
from webcaf.webcaf.models import Feedback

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


def notify_support_mailbox(feedback: Feedback) -> None:
    """The submission is committed. An email or outcome write failure must still lead to confirmation."""
    if feedback.notification_claim_token is None:
        logger.info("Feedback saved; no email sent because the template, mailbox or API key is not set")
        return
    try:
        outcome = send_claimed_notification(feedback)
    except Exception:
        logger.error("Feedback saved; notification outcome could not be recorded")
        return
    if outcome.failure:
        logger.error("Feedback saved but its email outcome was %s (%s)", outcome.status, outcome.failure)


@method_decorator(never_cache, name="dispatch")
class FeedbackView(FormView):
    """Give feedback page. Public: people with sign-in problems can report them."""

    template_name = "feedback/form.html"
    form_class = FeedbackForm
    success_url = reverse_lazy("feedback-sent")

    def get(self, request, *args, **kwargs):
        # Opening the form again closes the confirmation page of an earlier submission.
        request.session.pop(SENT_SESSION_KEY, None)
        request.session.pop(FEEDBACK_RETURNING_SESSION_KEY, None)
        page = referring_page(request)
        if page is None:
            request.session.pop(RETURN_SESSION_KEY, None)
        elif not page.startswith(reverse("feedback")):
            # Reloading the form or coming back from the confirmation keeps the first page.
            request.session[RETURN_SESSION_KEY] = page
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        # A new submission closes the confirmation of an earlier one until it is itself saved.
        # Saved at once: Django does not save the session when the answer is a server error.
        if request.session.pop(SENT_SESSION_KEY, None):
            request.session.save()
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["max_length"] = Feedback.MAX_LENGTH
        return context

    def form_valid(self, form):
        try:
            with transaction.atomic():
                feedback = Feedback.objects.create(
                    text=form.cleaned_data["feedback"],
                    email=form.cleaned_data["email"],
                    submitted_authenticated=(
                        self.request.user.is_authenticated and not is_administration_session(self.request)
                    ),
                    **initial_notification_fields(),
                )
        except AnyDatabaseError as error:
            # Handled here, not raised: an unhandled error would carry the form to Sentry.
            # Every database error, including a closed connection, which is not a DatabaseError.
            logger.error("Feedback could not be saved (%s)", type(error).__name__)
            # The service's own error page, which advises trying again later.
            return server_error(self.request)

        # Saved first, so receipt does not depend on Notify.
        self.request.session[SENT_SESSION_KEY] = True
        notify_support_mailbox(feedback)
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
        # Always the return step: where it leads is decided when the person presses it,
        # not now, because they can sign in or out while this page is open.
        context["back_url"] = reverse("feedback-back")
        return context


@method_decorator(never_cache, name="dispatch")
class FeedbackBackView(View):
    """
    Back to the service: decided by whether the person is signed in to WebCAF now.

    Signed out, or holding only a Django Admin session, which cannot open WebCAF
    pages: the start page. Signed in: the page the form was opened from, or the
    dashboard when that is not known.

    The return visit is marked in the session, so that if the page has gone or the
    person may no longer open it, FeedbackReturnFallbackMiddleware sends them to the
    dashboard. The page itself is only ever requested once, by the person.
    """

    def get(self, request):
        if not request.user.is_authenticated or is_administration_session(request):
            return redirect("index")
        page = request.session.get(RETURN_SESSION_KEY)
        # Checked when it was stored; checked again here so the redirect never leaves the site.
        if not page or not url_has_allowed_host_and_scheme(page, allowed_hosts=None):
            return redirect("my-account")
        request.session[FEEDBACK_RETURNING_SESSION_KEY] = {"page": page, "at": time.time()}
        return redirect(page)
