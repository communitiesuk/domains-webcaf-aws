from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.generic import FormView, TemplateView

from webcaf.service_availability import OutageResponse
from webcaf.webcaf.forms.council_registration import ConfirmCouncilForm, OtherCouncilsForm
from webcaf.webcaf.models import RegistrationStatus
from webcaf.webcaf.utils.council_registration import (
    ADDITIONAL_COUNCILS,
    CONFIRMED_COUNCIL,
    NEEDS_OTHER_COUNCILS,
    clear_council_selection,
    registration_entry,
    review_destination,
)
from webcaf.webcaf.utils.registration import registration_for


class RegistrationMixin:
    single_match_required = False
    confirmation_required = False

    def dispatch(self, request, *args, **kwargs):
        if not settings.COUNCIL_REGISTRATION_ENABLED:
            raise Http404
        destination, self.matches = registration_entry(request)
        if destination != "register-your-council":
            return redirect(destination)
        if self.single_match_required and len(self.matches) > 1:
            return redirect("select-councils")
        if self.confirmation_required and request.session.get(CONFIRMED_COUNCIL) != self.matches[0].pk:
            return redirect("confirm-council")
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
        clear_council_selection(self.request)
        return redirect("incorrect-council")


class OtherCouncilsView(LoginRequiredMixin, RegistrationMixin, FormView):
    template_name = "council-registration/other-councils.html"
    form_class = OtherCouncilsForm
    single_match_required = True
    confirmation_required = True
    review_pages = {"first": "check-first-registration", "join": "check-join-council"}

    def get_initial(self):
        initial = super().get_initial()
        answer = self.request.session.get(NEEDS_OTHER_COUNCILS)
        if answer is not None:
            initial["other_councils"] = "yes" if answer else "no"
        return initial

    def change_origin(self):
        # A Change link alone must never let a claimant skip Your details.
        origin = self.request.GET.get("change")
        if origin in self.review_pages and NEEDS_OTHER_COUNCILS in self.request.session:
            draft = registration_for(self.request.user, self.matches[0].pk)
            if draft and draft["status"] == RegistrationStatus.IN_PROGRESS:
                return origin
        return None

    def get_context_data(self, **kwargs):
        back = self.review_pages.get(self.change_origin(), "confirm-council")
        return super().get_context_data(council=self.matches[0], back=back, **kwargs)

    def form_valid(self, form):
        council_id = self.matches[0].pk
        if self.request.POST.get("council") != str(council_id):
            return redirect("confirm-council")

        origin = self.change_origin()
        session = self.request.session
        needs_others = form.cleaned_data["other_councils"] == "yes"
        session[NEEDS_OTHER_COUNCILS] = needs_others
        if not needs_others:
            session.pop(ADDITIONAL_COUNCILS, None)

        additional = session.get(ADDITIONAL_COUNCILS, [])
        if needs_others and (not origin or not additional):
            # Screen 29 needs the Change context to return to review after selection.
            query = {"change": origin} if origin else None
            return redirect(reverse("select-other-councils", query=query))
        if origin:
            return redirect(review_destination(council_id, additional))
        return redirect("registration-details")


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
