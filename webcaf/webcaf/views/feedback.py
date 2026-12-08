from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.generic import FormView, TemplateView

from webcaf.webcaf.forms.feedback import FeedbackForm
from webcaf.webcaf.models import Feedback

# Set once feedback is saved, so the confirmation page cannot be opened on its own.
SENT_SESSION_KEY = "feedback_sent"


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
        Feedback.objects.create(text=form.cleaned_data["feedback"], email=form.cleaned_data["email"])
        self.request.session[SENT_SESSION_KEY] = True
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
