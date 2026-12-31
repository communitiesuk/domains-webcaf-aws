"""Organisation-scoped LG WebCAF role checks. Existing journeys use utils.permission."""

from typing import Literal

from django.contrib.auth.mixins import AccessMixin
from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied, ValidationError

from webcaf.webcaf.models import Organisation, UserProfile, UserProfileRole
from webcaf.webcaf.utils.role_assignments import validate_role_eligibility
from webcaf.webcaf.utils.role_combinations import SUPPORTED_ROLE_CODES, validate_role_combination
from webcaf.webcaf.utils.session import SessionUtil

RoleCodes = tuple[str, ...] | list[str] | set[str] | frozenset[str]
RoleMatch = Literal["any", "all"]


class LGPermissionUtil:
    """Evaluate the complete set of current assignments for one membership."""

    @staticmethod
    def has_roles(
        user: User | AnonymousUser | None,
        profile: UserProfile | None,
        organisation: Organisation | None,
        roles: RoleCodes,
        *,
        match: RoleMatch,
    ) -> bool:
        if not user or not user.is_authenticated or not user.is_active or not user.pk:
            return False
        if not isinstance(profile, UserProfile) or not isinstance(organisation, Organisation):
            return False
        if (
            not profile.pk
            or not organisation.pk
            or profile.user_id != user.pk
            or profile.organisation_id != organisation.pk
        ):
            return False
        if match not in ("any", "all") or not isinstance(roles, (tuple, list, set, frozenset)) or not roles:
            return False
        if any(not isinstance(code, str) or code not in SUPPORTED_ROLE_CODES for code in roles):
            return False

        # Recheck the stored identity, account status and organisation in the same
        # query as the grants. A request or prefetched profile can be stale.
        assignments = UserProfileRole.objects.filter(
            user_profile_id=profile.pk,
            user_profile__user_id=user.pk,
            user_profile__access_status=UserProfile.AccessStatus.ACTIVE,
            user_profile__user__is_active=True,
            user_profile__organisation_id=organisation.pk,
            organisation_id=organisation.pk,
        ).values_list("user_role__code", "user_role__group", "organisation__organisation_type")

        assigned = set()
        try:
            for code, group, organisation_type in assignments:
                validate_role_eligibility(organisation_type, group)
                assigned.add(code)
            # Validate grants, not the alternatives in an "any" requirement.
            validate_role_combination(assigned)
        except ValidationError:
            return False

        if match == "all":
            return assigned.issuperset(roles)
        return not assigned.isdisjoint(roles)

    @classmethod
    def has_role(cls, user, profile, organisation, role: str) -> bool:
        return cls.has_roles(user, profile, organisation, (role,), match="all")

    @classmethod
    def has_any_role(cls, user, profile, organisation, roles: RoleCodes) -> bool:
        return cls.has_roles(user, profile, organisation, roles, match="any")

    @classmethod
    def has_all_roles(cls, user, profile, organisation, roles: RoleCodes) -> bool:
        return cls.has_roles(user, profile, organisation, roles, match="all")

    @classmethod
    def require_roles(cls, user, profile, organisation, roles: RoleCodes, *, match: RoleMatch) -> None:
        if not cls.has_roles(user, profile, organisation, roles, match=match):
            raise PermissionDenied("You do not have the required roles in this organisation.")


class LGRoleCheckMixin(AccessMixin):
    """Views must supply both the required LG codes and the target organisation."""

    required_roles: RoleCodes = ()
    role_match: RoleMatch = "all"

    def get_permission_organisation(self) -> Organisation | None:
        """Return the organisation owning the resource being accessed."""
        return None

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        profile = SessionUtil.get_current_user_profile(request)
        if profile is None:
            return self.handle_no_permission()
        LGPermissionUtil.require_roles(
            request.user, profile, self.get_permission_organisation(), self.required_roles, match=self.role_match
        )
        return super().dispatch(request, *args, **kwargs)
