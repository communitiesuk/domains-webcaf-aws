"""First-time registration choices. A domain match never confers council access."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest

from webcaf.webcaf.models import (
    LIVE_REGISTRATION_STATUSES,
    AllowedEmailDomain,
    Organisation,
    OrganisationEmailDomain,
    OrgRegistration,
    RegistrationStatus,
)
from webcaf.webcaf.utils.registration import submitted_registration_statuses
from webcaf.webcaf.utils.session import SessionUtil

CONFIRMED_COUNCIL = "registration_confirmed_council_id"
NEEDS_OTHER_COUNCILS = "registration_needs_other_councils"
ADDITIONAL_COUNCILS = "registration_additional_council_ids"
STATUS_DESTINATIONS: dict[str, str] = {
    RegistrationStatus.WAITING: "registration-pending",
    RegistrationStatus.APPROVED: "registration-approved",
    RegistrationStatus.NOT_APPROVED: "registration-not-approved",
    RegistrationStatus.COMPLETED: "registration-completed",
}


def clear_council_selection(request: HttpRequest) -> None:
    """Discard answers that depend on the council confirmed on Screen 01."""
    for key in (CONFIRMED_COUNCIL, NEEDS_OTHER_COUNCILS, ADDITIONAL_COUNCILS):
        request.session.pop(key, None)


def review_destination(council_id: int, additional_councils: list[int]) -> str:
    """Re-evaluate the journey after a change, including registrations submitted by other claimants."""
    if additional_councils:
        return "check-multiple-councils"
    if OrgRegistration.objects.filter(organisation_id=council_id, status__in=LIVE_REGISTRATION_STATUSES).exists():
        return "check-join-council"
    return "check-first-registration"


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
        clear_council_selection(request)
        return "my-account", []
    statuses = submitted_registration_statuses(request.user)
    if statuses:
        clear_council_selection(request)
        if len(statuses) == 1:
            return STATUS_DESTINATIONS[statuses[0]], []
        return "registration-status", []

    matches = matching_councils(request.user.email)
    # A previous Yes is valid only while the same council is the sole match.
    if len(matches) != 1 or matches[0].pk != request.session.get(CONFIRMED_COUNCIL):
        clear_council_selection(request)
    if not matches:
        return "email-not-linked-to-council", []
    return "register-your-council", matches
