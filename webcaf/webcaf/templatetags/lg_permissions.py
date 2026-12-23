"""Visibility only. Always enforce access on the server too."""

from django import template

from webcaf.webcaf.models import Organisation
from webcaf.webcaf.utils.lg_permissions import LGPermissionUtil, RoleCodes, RoleMatch
from webcaf.webcaf.utils.session import SessionUtil

register = template.Library()


@register.simple_tag(takes_context=True)
def lg_has_roles(context, organisation: Organisation, roles: RoleCodes, *, match: RoleMatch = "all") -> bool:
    request = context.get("request")
    if request is None:
        return False
    profile = SessionUtil.get_current_user_profile(request)
    return LGPermissionUtil.has_roles(request.user, profile, organisation, roles, match=match)
