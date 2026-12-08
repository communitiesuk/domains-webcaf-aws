import logging
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import DatabaseError, transaction
from django.http import HttpRequest
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.generic import FormView, TemplateView

from webcaf.webcaf.forms.feedback import FeedbackForm
from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, send_notify_email

# Nothing logged here may contain the feedback text or the email address.
logger = logging.getLogger(__name__)

# Set once feedback is saved, so the confirmation page cannot be opened on its own.
SENT_SESSION_KEY = "feedback_sent"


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
        "page": feedback.source_path or "Not known",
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

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["max_length"] = Feedback.MAX_LENGTH
        return context

    def form_valid(self, form):
        try:
            with transaction.atomic():
                feedback = Feedback.objects.create(text=form.cleaned_data["feedback"], email=form.cleaned_data["email"])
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
        context["back_url"] = reverse("my-account" if self.request.user.is_authenticated else "index")
        return context
