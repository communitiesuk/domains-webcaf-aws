# LG WebCAF permission checks

Use `webcaf.webcaf.utils.lg_permissions` for journeys with agreed LG permissions.
Existing journeys continue to use GovAssure permissions. The examples below
illustrate role matching without giving any role permission to perform a
particular business action.

## Checking a membership

Pass the authenticated user, the acting `UserProfile` and the organisation
that owns the resource. Derive the organisation from the server-side object
or a scoped queryset. A URL parameter, submitted profile or selected membership
alone cannot establish which organisation owns a resource.

```python
from webcaf.webcaf.utils.lg_permissions import LGPermissionUtil
from webcaf.webcaf.utils.session import SessionUtil

profile = SessionUtil.get_current_user_profile(request)
organisation = resource.organisation
roles = ("caf_lead", "collaborator")

LGPermissionUtil.has_role(request.user, profile, organisation, "caf_lead")
LGPermissionUtil.has_any_role(request.user, profile, organisation, roles)
LGPermissionUtil.has_all_roles(request.user, profile, organisation, roles)

# Enforce the requirement before accessing protected data or making a change.
LGPermissionUtil.require_roles(request.user, profile, organisation, roles, match="all")
```

`has_roles` returns a boolean. Pass `match="any"` or `match="all"` to it or
to `require_roles`, which raises Django's `PermissionDenied` on failure.
Use a non-empty tuple, list, set or frozenset of stable `UserRole.code` strings.
An empty requirement, invalid mode
or unknown code denies the entire check, even if another code matches. An
`any` check can list mutually exclusive alternatives. An `all` check requires
every code on the **same membership**.

Each evaluation reads the current `UserProfileRole` rows in one query, checking
the stored membership owner, active account and both organisation references.
It validates the full set of grants using the same organisation eligibility and
role combination rules as the assignment service. The check denies access if
the membership is missing, has no grants or has an invalid set of grants.
Session selection and prefetched assignments cannot substitute for this check.
Grants and revocations take effect at the next evaluation. There is no legacy
role, staff or superuser override.

The check is a point-in-time read. Keep resource ownership, workflow state and
other business conditions in the server-side operation. For writes requiring
protection against concurrent revocation, recheck inside the transaction after
acquiring the appropriate locks. Follow the organisation-then-profile lock order
in [the assignment service](USER_PROFILE_ROLES.md). Continue to use `grant_role`,
`revoke_role` and `remove_membership` for audited changes.

## Views and templates

Place `LGRoleCheckMixin` first in the view's inheritance list. Set `required_roles`
and derive `get_permission_organisation()` from the same resource the handler
will use. For example, given a `ScopedDetailView` that loads its object once
from an organisation-scoped queryset:

```python
from webcaf.webcaf.utils.lg_permissions import LGRoleCheckMixin


class ExampleView(LGRoleCheckMixin, ScopedDetailView):
    required_roles = ("caf_lead", "collaborator")
    role_match = "any"

    def get_permission_organisation(self):
        return self.get_object().organisation
```

The mixin checks every HTTP method before dispatch. It defaults to `all` and
denies access if the requirement or target organisation is missing. Anonymous
requests follow Django's login handling. Keep querysets scoped to the active
organisation, including on POST, and enforce any additional action-specific
requirements in the operation itself.

Use the same server-defined requirements for visibility. Django's generic
views expose the view as `view` in the template context. The tag uses
the request's user and selected profile. It defaults to `all` and returns false
without a request. Assign the result once and reuse it in the template.

```django
{% load lg_permissions %}
{% lg_has_roles object.organisation view.required_roles match=view.role_match as allowed %}
{% if allowed %}...{% endif %}
```

Hiding a control cannot protect its endpoint. Test direct requests independently.

## Where legacy roles are used

Paths below are relative to `webcaf/webcaf/`. Check both the shared helpers
and the journey-specific code when planning a transition.

- **Shared checks:** `utils/permission.py` contains `PermissionUtil` action
  checks and `UserRoleCheckMixin.dispatch`, which uses each view's
  `get_allowed_roles()`. `templatetags/permission_extras.py` exposes action
  checks to templates. `utils/session.py` resolves the acting profile.
- **Account and systems:** `views/account.py` redirects reviewers and assessors.
  `views/system.py` restricts system management to `cyber_advisor`.
- **User management:** `views/user_profiles.py` permits `cyber_advisor` and
  `organisation_lead`. `forms/user_profile.py` restricts editing the cyber advisor role.
  `templates/users/users.html` controls action links. `utils/role_assignments.py`
  rechecks legacy removal authority under locks in `remove_membership`.
- **Assessments:** `views/assesment.py` allows `organisation_lead` and
  `organisation_user` to edit drafts, adds `cyber_advisor` for the overview
  and restricts creation and Excel import/export to `organisation_lead`.
  `caf/views/factory.py` checks edit access. `views/sections.py` restricts
  submission and confirmation to `organisation_lead`. Its submitted assessment
  views also accept `cyber_advisor`, while `current_user_can_view_submitted_assessment`
  only accepts `organisation_lead`. Check both paths when agreeing new rules.
- **Reviews:** `views/assessor/util.py` checks access, filters reviews by type
  and sets editability. `views/assessor/review.py` limits finalisation and
  its visibility to `assessor` and `reviewer`.
- **Targeted Improvement Plans:** `tip/util.py` controls access and editability.
  `tip/views.py` applies additional confirmation and read-only rules.

Some references serve other purposes. `models.py`, `admin.py` and journey
views record role snapshots or select notification recipients. `review_tags.py`,
`form_extras.py` and the organisation and user templates display labels.
Review these separately to preserve historical records and communications.
Django Admin permissions, assignment write permissions, database constraints
and audit history remain independent controls.

## Moving one journey at a time

1. Agree the roles, matching mode, organisation scope and any other conditions
   for each action. Confirm the intended users have valid LG assignments.
   Never infer an LG grant from a legacy role.
2. Identify each entry point, including direct URLs, write handlers, queryset
   filters and template links. Define the agreed requirement once in Python.
3. Verify allow and deny cases, including multiple memberships, revoked roles,
   direct POSTs and conflicting legacy/LG results. Keep coverage for other journeys.
4. Switch the journey's server and UI checks together. Remove its corresponding
   legacy gates; never authorise via `legacy_allowed or lg_allowed`. Retain
   unrelated ownership, authentication and workflow checks.
5. Update this inventory. Retire `UserProfile.role` only after all consumers
   have transitioned and historical and operational uses have been addressed.
