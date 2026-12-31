"""First-time registration choices. A domain match never confers council access."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest

from webcaf.webcaf.models import AllowedEmailDomain, Organisation, OrganisationEmailDomain
from webcaf.webcaf.utils.registration import has_submitted_registration
from webcaf.webcaf.utils.session import SessionUtil

CONFIRMED_COUNCIL = "registration_confirmed_council_id"


def matching_councils(email: str) -> list[Organisation]:
    """An exact domain can be shared by councils, including as a secondary domain."""
    if not email or email.count("@") != 1 or email.startswith("@"):
        return []
    try:
        domain = AllowedEmailDomain.normalise_domain(email.split("@")[1])
    except ValidationError:
        return []
    # The unique organisation/domain constraint gives one result per council.
    return list(
        Organisation.objects.filter(
            organisation_type="council",
            email_domain_links__domain__domain=domain,
            email_domain_links__status=OrganisationEmailDomain.Status.ACTIVE,
        ).order_by("name")
    )


def registration_entry(request: HttpRequest) -> tuple[str, list[Organisation]]:
    """Resolve the starting page and eligible councils on sign-in and on every form request."""
    if not request.user.is_authenticated or request.user.is_staff:
        raise PermissionDenied
    if SessionUtil.resolve_current_user_profile(request):
        request.session.pop(CONFIRMED_COUNCIL, None)
        return "my-account", []
    if has_submitted_registration(request.user):
        request.session.pop(CONFIRMED_COUNCIL, None)
        return "registration-status", []

    matches = matching_councils(request.user.email)
    # A previous Yes is valid only while the same council is the sole match.
    if len(matches) != 1 or matches[0].pk != request.session.get(CONFIRMED_COUNCIL):
        request.session.pop(CONFIRMED_COUNCIL, None)
    if not matches:
        return "email-not-linked-to-council", []
    return "register-your-council", matches
