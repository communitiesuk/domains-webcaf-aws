from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.generic import TemplateView

from webcaf.webcaf.models import Assessment, System, UserProfile
from webcaf.webcaf.utils.council_registration import CONFIRMED_COUNCIL, registration_entry
from webcaf.webcaf.utils.permission import PermissionUtil
from webcaf.webcaf.utils.session import SessionUtil


class AccountView(LoginRequiredMixin, TemplateView):
    """
    Handles the user account view which provides user account management and displays specific
    profile-related data. It is accessible only to authenticated users and serves as an entry point
    for rendering user-specific data upon successful login.

    :ivar template_name: Path to the HTML template used for rendering the user account page.
    :type template_name: str
    :ivar login_url: URL to redirect unauthenticated users for login.
    :type login_url: str
    """

    template_name = "user-pages/my-account.html"

    requires_assessment_access = False

    def get_context_data(self, **kwargs):
        """
        Get the current user's profile and set the session variables.
        also set the request context for rendering.
        :param kwargs:
        :return:
        """
        data = super().get_context_data(**kwargs)
        current_profile = SessionUtil.resolve_current_user_profile(self.request)
        if current_profile:
            # Data used by the page.
            data["current_profile"] = current_profile
            data["profile_count"] = self.request.session.get("profile_count", 1)
            data["system_count"] = System.objects.filter(organisation=data["current_profile"].organisation).count()
            if not PermissionUtil.current_user_can_view_assessments(current_profile):
                if self.requires_assessment_access:
                    raise PermissionDenied
                data.update(draft_assessments=[], submitted_assessments=[], completed_assessment_count=0)
                return data
            all_assessments = list(
                Assessment.objects.filter(
                    system__organisation=data["current_profile"].organisation, status__in=["draft", "submitted"]
                )
                .only(
                    "id",
                    "system__name",
                    "caf_profile",
                    "system__organisation__name",
                    "created_on",
                    "last_updated",
                    "assessment_period",
                    "created_by__username",
                    "assessments_data",
                )
                .order_by("-last_updated")
            )
            data["draft_assessments"] = [assessment for assessment in all_assessments if assessment.status == "draft"]
            data["submitted_assessments"] = [
                assessment for assessment in all_assessments if assessment.status == "submitted"
            ]
            data["completed_assessment_count"] = sum(
                1 for draft_assessment in data["draft_assessments"] if draft_assessment.is_complete()
            )

        return data

    def get_or_pick_user_profile(self) -> UserProfile | None:
        return SessionUtil.resolve_current_user_profile(self.request)

    def get(self, request, *args, **kwargs):
        """
        Initial page after logging in
        :param request:
        :param args:
        :param kwargs:
        :return:
        """

        current_profile = self.get_or_pick_user_profile()
        if current_profile:
            request.session.pop(CONFIRMED_COUNCIL, None)
            if current_profile.role in ["assessor", "reviewer"]:
                return redirect("review-list")
        elif (
            settings.COUNCIL_REGISTRATION_ENABLED
            and settings.SSO_MODE == "internal-access"
            and request.resolver_match.view_name == "my-account"
        ):
            destination, _ = registration_entry(request)
            return redirect(destination)

        data = self.get_context_data(**kwargs)
        # Set a draft assessment as empty as we are starting a new flow
        request.session["draft_assessment"] = {}
        if "current_profile" not in data:
            return render(self.request, "user-pages/no-profile-setup.html", status=403)
        return super().get(request, *args, **kwargs)


class ViewDraftAssessmentsView(AccountView):
    """
    Represents a view for displaying draft assessments in the user's account.

    This class inherits from `MyAccountView` and sets the template for displaying
    draft assessments. It is used for rendering user-specific draft assessments
    on the corresponding user interface.

    :ivar template_name: The path to the HTML template file used for rendering
        the draft assessments page.
    :type template_name: str
    """

    requires_assessment_access = True
    template_name = "user-pages/draft-assessments.html"

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        data["breadcrumbs"] = [{"url": reverse("my-account"), "text": "Back", "class": "govuk-back-link"}]
        return data
