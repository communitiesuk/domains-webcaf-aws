from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.views.generic import FormView, TemplateView

from webcaf.service_availability import OutageResponse
from webcaf.webcaf.forms.council_registration import ConfirmCouncilForm
from webcaf.webcaf.utils.council_registration import CONFIRMED_COUNCIL, registration_entry


class RegistrationMixin:
    single_match_required = False

    def dispatch(self, request, *args, **kwargs):
        if not settings.COUNCIL_REGISTRATION_ENABLED:
            raise Http404
        destination, self.matches = registration_entry(request)
        if destination != "register-your-council":
            return redirect(destination)
        if self.single_match_required and len(self.matches) > 1:
            return redirect("select-councils")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(council_registration=True, title_separator="–", **kwargs)


class RegisterCouncilView(LoginRequiredMixin, RegistrationMixin, TemplateView):
    template_name = "council-registration/register.html"

    def post(self, request):
        if len(self.matches) > 1:
            return redirect("select-councils")
        return redirect("confirm-council")


class ConfirmCouncilView(LoginRequiredMixin, RegistrationMixin, FormView):
    template_name = "council-registration/confirm.html"
    form_class = ConfirmCouncilForm
    single_match_required = True

    def get_context_data(self, **kwargs):
        return super().get_context_data(council=self.matches[0], **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["council_name"] = self.matches[0].name
        if self.request.session.get(CONFIRMED_COUNCIL) == self.matches[0].pk:
            kwargs["initial"]["confirmation"] = "yes"
        return kwargs

    def form_valid(self, form):
        # Never use the posted ID to pick the council. If the mapping changed,
        # the claimant must see the new question before their answer can apply.
        if self.request.POST.get("suggestion") != str(self.matches[0].pk):
            return redirect("confirm-council")
        if form.cleaned_data["confirmation"] == "yes":
            self.request.session[CONFIRMED_COUNCIL] = self.matches[0].pk
            return redirect("other-councils")
        self.request.session.pop(CONFIRMED_COUNCIL, None)
        return redirect("incorrect-council")


def registration_step_unavailable(request):
    """Reserved destinations for returning claimants and the onward registration steps."""
    if not settings.COUNCIL_REGISTRATION_ENABLED:
        raise Http404
    # Unlike a system outage, this page needs the signed-in request for the sign-out form.
    content = render_to_string(
        "service-unavailable.html",
        {"outage_copy": settings.OUTAGE_COPY, "council_registration": True},
        request=request,
    )
    return OutageResponse(content, status=503)
