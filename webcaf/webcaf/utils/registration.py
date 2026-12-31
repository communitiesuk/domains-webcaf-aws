"""Council registration services. Callers supply the authenticated actor, never a posted user ID."""

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from webcaf.webcaf.models import (
    LIVE_REGISTRATION_STATUSES,
    Organisation,
    OrgRegistration,
    RegistrationStatus,
    UserProfile,
)


class JoinRequired(ValidationError):
    """CS-963 must route this claimant into the separate join workflow."""


def _require_user(user: User):
    if not user or not user.pk or not user.is_authenticated or not user.is_active:
        raise PermissionDenied


def _owned(user: User):
    _require_user(user)
    return OrgRegistration.objects.filter(claimant=user, user_profile__user=user)


def _rejections(user: User):
    return OrgRegistration.objects.filter(claimant=user, status=RegistrationStatus.NOT_APPROVED)


def _check_resubmission(user: User, organisation_id: int):
    if _rejections(user).filter(organisation_id=organisation_id).exists():
        raise ValidationError("A rejected registration cannot be resubmitted.")


def _claimant_registrations(user: User):
    # Rejections remain visible to the original claimant after profile removal.
    return _owned(user) | _rejections(user)


def submitted_registration_statuses(user: User) -> list[str]:
    """Keep one status per submission, even when several councils have the same status."""
    return list(
        _claimant_registrations(user).exclude(status=RegistrationStatus.IN_PROGRESS).values_list("status", flat=True)
    )


def registration_for(user: User, organisation_id: int):
    """Claimant-facing state excludes internal reviewer information."""
    return (
        _claimant_registrations(user)
        .filter(organisation_id=organisation_id)
        .order_by(F("decided_at").desc(nulls_last=True), "-pk")
        .values("id", "organisation_id", "status", "submitted_at", "completed_at")
        .first()
    )


@sensitive_variables()
@transaction.atomic
def save_details(user: User, organisation_id: int, *, full_name: str, job_title: str = "") -> OrgRegistration:
    """Persist a validated Screen 03 draft for a council selected by the registration journey."""
    _require_user(user)
    council = Organisation.objects.select_for_update().get(pk=organisation_id, organisation_type="council")
    _check_resubmission(user, council.pk)
    profile, _ = UserProfile.objects.select_for_update().get_or_create(
        organisation=council, user=user, defaults={"access_status": UserProfile.AccessStatus.PENDING}
    )
    if profile.has_access:
        raise ValidationError("An active profile already exists.")
    registration, _ = OrgRegistration.objects.select_for_update().get_or_create(
        user_profile=profile, organisation=council, defaults={"claimant": user}
    )
    if registration.claimant_id != user.pk or registration.status != RegistrationStatus.IN_PROGRESS:
        raise ValidationError("Only draft registration details can be edited.")
    profile.full_name = full_name.strip()
    profile.job_title = job_title.strip()
    if not profile.full_name:
        raise ValidationError({"full_name": "Enter your full name"})
    profile.clean_fields()
    profile.save(update_fields=["full_name", "job_title"])
    return registration


@transaction.atomic
def submit_registration(user: User, registration_id: int) -> tuple[int, bool]:
    """Return (registration_id, newly_submitted). Only a new submission should trigger E00."""
    owned = _owned(user)
    council_id = owned.values_list("organisation_id", flat=True).get(pk=registration_id)
    Organisation.objects.select_for_update().get(pk=council_id, organisation_type="council")
    registration = owned.select_for_update().get(pk=registration_id, organisation_id=council_id)
    if registration.submitted_at is not None:
        return registration.pk, False
    _check_resubmission(user, council_id)
    if registration.status != RegistrationStatus.IN_PROGRESS or registration.user_profile.has_access:
        raise ValidationError("Registration cannot be submitted.")
    if OrgRegistration.objects.filter(organisation_id=council_id, status__in=LIVE_REGISTRATION_STATUSES).exists():
        raise JoinRequired("A first registration already exists.", code="join_required")
    registration.status = RegistrationStatus.WAITING
    registration.submitted_at = timezone.now()
    registration.save(update_fields=["status", "submitted_at", "updated_at"])
    return registration.pk, True


@sensitive_variables()
@transaction.atomic
def record_decision(
    actor: User, registration_id: int, *, outcome: RegistrationStatus, comment: str = ""
) -> tuple[OrgRegistration, bool]:
    """Record the result of offline checks. Replays cannot rewrite the original decision."""
    _require_user(actor)
    if not actor.is_staff or not actor.has_perm("webcaf.decide_orgregistration"):
        raise PermissionDenied
    if outcome not in (RegistrationStatus.APPROVED, RegistrationStatus.NOT_APPROVED):
        raise ValidationError("Invalid registration decision.")
    registration = OrgRegistration.objects.select_for_update().get(pk=registration_id)
    if registration.decided_at and (
        registration.status == outcome
        or (registration.status == RegistrationStatus.COMPLETED and outcome == RegistrationStatus.APPROVED)
    ):
        return registration, False
    if registration.status != RegistrationStatus.WAITING or not registration.user_profile_id:
        raise ValidationError("Registration is not awaiting a decision.")
    registration.status = outcome
    registration.decided_by = actor
    registration.decided_at = timezone.now()
    registration.decision_comment = comment.strip()
    registration.save(update_fields=["status", "decided_by", "decided_at", "decision_comment", "updated_at"])
    return registration, True


@transaction.atomic
def complete_registration(actor: User, registration_id: int) -> OrgRegistration:
    """Explicit completion only. The event triggering this transition is still to be agreed."""
    _require_user(actor)
    if not actor.is_staff or not actor.has_perm("webcaf.change_orgregistration"):
        raise PermissionDenied
    registration = OrgRegistration.objects.select_for_update().get(pk=registration_id)
    if registration.status == RegistrationStatus.COMPLETED:
        return registration
    if registration.status != RegistrationStatus.APPROVED:
        raise ValidationError("Only an approved registration can be completed.")
    registration.status = RegistrationStatus.COMPLETED
    registration.completed_at = timezone.now()
    registration.save(update_fields=["status", "completed_at", "updated_at"])
    return registration
