import logging
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import Error as AnyDatabaseError
from django.db import transaction
from django.http import HttpRequest
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import FormView, TemplateView

from webcaf.auth import is_administration_session
from webcaf.middleware import FEEDBACK_RETURNING_SESSION_KEY
from webcaf.service_availability import server_error
from webcaf.webcaf.forms.feedback import FeedbackForm
from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, send_notify_email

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


def save_notification_outcome(feedback: Feedback, status: str, failure: str) -> None:
    now = timezone.now()
    values = {"notification_status": status, "notification_attempted_at": now, "notification_failure": failure}
    if status == Feedback.NotificationStatus.ACCEPTED:
        values["notified_at"] = now
    Feedback.objects.filter(pk=feedback.pk).update(**values)


def record_notification_outcome(feedback: Feedback, status: str, failure: str = "") -> None:
    """Record what happened to the email against the feedback. Never raises: the feedback is saved."""
    try:
        save_notification_outcome(feedback, status, failure[:100])
    except AnyDatabaseError as error:
        logger.error(
            "Feedback %s: its notification outcome (%s) could not be recorded (%s)",
            feedback.pk,
            status,
            type(error).__name__,
        )


def notify_support_mailbox(feedback: Feedback, request: HttpRequest) -> None:
    """
    Email saved feedback to the support mailbox and record the outcome against it.

    A failure never reaches the person. Until an attempt is made the feedback keeps
    the status it was saved with, "not attempted".
    """
    template_id = settings.NOTIFY_FEEDBACK_TEMPLATE_ID
    mailbox = settings.FEEDBACK_NOTIFY_EMAIL
    if not template_id or not mailbox or not settings.NOTIFY_API_KEY:
        # No request can be made, so this is not a failed attempt.
        logger.info("Feedback %s saved; no email sent because the template, mailbox or API key is not set", feedback.pk)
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
    except Exception as error:
        # Only the kind of failure is kept: an error message can quote the feedback.
        reason = ", ".join(error.categories) if isinstance(error, NotifyError) else type(error).__name__
        if isinstance(error, NotifyError) and error.accepted_without_response_count and not error.failed_count:
            # Notify took the email, so it may have gone. Kept apart from a failure,
            # because sending it again could send it twice.
            logger.error(
                "Feedback %s saved; Notify accepted its email but its reply could not be read (%s)",
                feedback.pk,
                reason,
            )
            record_notification_outcome(feedback, Feedback.NotificationStatus.UNRESOLVED, reason)
            return
        logger.error("Feedback %s saved but its email to the support mailbox failed (%s)", feedback.pk, reason)
        record_notification_outcome(feedback, Feedback.NotificationStatus.FAILED, reason)
        return

    record_notification_outcome(feedback, Feedback.NotificationStatus.ACCEPTED)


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
                )
        except AnyDatabaseError as error:
            # Handled here, not raised: an unhandled error would carry the form to Sentry.
            # Every database error, including a closed connection, which is not a DatabaseError.
            logger.error("Feedback could not be saved (%s)", type(error).__name__)
            # The service's own error page, which advises trying again later.
            return server_error(self.request)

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
