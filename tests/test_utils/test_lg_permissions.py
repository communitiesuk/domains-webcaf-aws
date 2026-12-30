from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse
from django.template import Context, Template
from django.test import RequestFactory, TestCase
from django.views import View

from webcaf.webcaf.models import Organisation, UserProfile, UserProfileRole, UserRole
from webcaf.webcaf.utils.lg_permissions import LGPermissionUtil, LGRoleCheckMixin
from webcaf.webcaf.utils.permission import PermissionUtil
from webcaf.webcaf.utils.role_assignments import grant_role, revoke_role
from webcaf.webcaf.views.user_profiles import UserProfilesView


class ExampleView(LGRoleCheckMixin, View):
    """Test-only endpoint; no application journey is assigned these requirements."""

    required_roles = ("caf_lead", "collaborator")

    def get_permission_organisation(self):
        return self.kwargs.get("organisation")

    def get(self, request, **kwargs):
        return HttpResponse("allowed")

    post = get


class LGPermissionTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = User.objects.create_superuser(username="operator", password=None)
        cls.user = User.objects.create_user(username="member")
        cls.council = Organisation.objects.create(name="First", organisation_type="council", gss_code="E06000001")
        cls.other = Organisation.objects.create(name="Second", organisation_type="council", gss_code="E06000002")
        cls.profile = UserProfile.objects.create(
            access_status=UserProfile.AccessStatus.ACTIVE,
            user=cls.user,
            organisation=cls.council,
            role="organisation_user",
        )
        cls.other_profile = UserProfile.objects.create(
            access_status=UserProfile.AccessStatus.ACTIVE, user=cls.user, organisation=cls.other
        )

    def grant(self, code, profile=None):
        return grant_role((profile or self.profile).pk, UserRole.objects.get(code=code).pk, self.operator)

    def request(self, method="get"):
        request = getattr(RequestFactory(), method)("/")
        request.user = self.user
        request.session = {"current_profile_id": self.profile.pk}
        return request

    def test_single_role_uses_stable_code_even_after_display_name_change(self):
        assignment = self.grant("caf_lead")
        UserRole.objects.filter(pk=assignment.user_role_id).update(role_name="Changed")
        with self.assertNumQueries(1):
            self.assertTrue(LGPermissionUtil.has_role(self.user, self.profile, self.council, "caf_lead"))
        for code in ("Changed", "CAF Lead", assignment.user_role_id, "collaborator", "unknown"):
            with self.subTest(code=code):
                self.assertFalse(LGPermissionUtil.has_role(self.user, self.profile, self.council, code))

    def test_any_and_all_use_the_complete_permitted_assignment_set(self):
        self.grant("caf_lead")
        self.grant("collaborator")
        scope = self.user, self.profile, self.council
        self.assertTrue(LGPermissionUtil.has_all_roles(*scope, {"caf_lead", "collaborator"}))
        self.assertFalse(LGPermissionUtil.has_all_roles(*scope, {"caf_lead", "systems_mapper"}))
        self.assertFalse(LGPermissionUtil.has_any_role(*scope, {"approver", "systems_mapper"}))
        # Mutually exclusive roles can still be alternatives.
        self.assertTrue(LGPermissionUtil.has_any_role(*scope, {"approver", "collaborator"}))
        self.grant("systems_mapper")
        self.assertTrue(LGPermissionUtil.has_all_roles(*scope, ["caf_lead", "collaborator", "systems_mapper"]))

    def test_empty_malformed_or_partly_unknown_requirements_deny_even_if_one_role_matches(self):
        self.grant("caf_lead")
        scope = self.user, self.profile, self.council
        for roles in (None, (), set(), "caf_lead", {"caf_lead": True}, ["caf_lead", "typo"], ["caf_lead", []]):
            for match in ("any", "all"):
                with self.subTest(roles=roles, match=match):
                    self.assertFalse(LGPermissionUtil.has_roles(*scope, roles, match=match))
        self.assertFalse(LGPermissionUtil.has_roles(*scope, ["caf_lead"], match="either"))

    def test_missing_or_unsaved_context_and_anonymous_or_inactive_accounts_are_denied(self):
        self.grant("caf_lead")
        for user in (None, AnonymousUser(), User(), self.operator):
            self.assertFalse(LGPermissionUtil.has_role(user, self.profile, self.council, "caf_lead"))
        for profile in (None, UserProfile(user=self.user, organisation=self.council)):
            self.assertFalse(LGPermissionUtil.has_role(self.user, profile, self.council, "caf_lead"))
        for organisation in (None, Organisation()):
            self.assertFalse(LGPermissionUtil.has_role(self.user, self.profile, organisation, "caf_lead"))
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertFalse(LGPermissionUtil.has_role(self.user, self.profile, self.council, "caf_lead"))

    def test_no_legacy_or_superuser_fallback_without_assignments(self):
        profile = UserProfile.objects.create(
            access_status=UserProfile.AccessStatus.ACTIVE,
            user=self.operator,
            organisation=self.council,
            role="cyber_advisor",
        )
        self.assertTrue(PermissionUtil.current_user_can_create_system(profile))
        self.assertFalse(LGPermissionUtil.has_role(self.operator, profile, self.council, "caf_lead"))
        self.assertFalse(LGPermissionUtil.has_role(self.operator, profile, self.council, "cyber_advisor"))
        self.assertFalse(LGPermissionUtil.has_any_role(self.user, self.profile, self.council, ["caf_lead"]))
        self.assertFalse(LGPermissionUtil.has_all_roles(self.user, self.profile, self.council, ["caf_lead"]))

    def test_roles_do_not_transfer_or_combine_across_memberships(self):
        self.grant("caf_lead")
        self.grant("collaborator", self.other_profile)
        self.assertTrue(LGPermissionUtil.has_role(self.user, self.other_profile, self.other, "collaborator"))
        self.assertFalse(LGPermissionUtil.has_role(self.user, self.other_profile, self.other, "caf_lead"))
        self.assertFalse(LGPermissionUtil.has_role(self.user, self.profile, self.other, "caf_lead"))
        self.assertFalse(
            LGPermissionUtil.has_all_roles(self.user, self.profile, self.council, {"caf_lead", "collaborator"})
        )

    def test_stale_profile_cannot_authorise_after_transfer_or_deletion(self):
        stored = UserProfile.objects.get(pk=self.profile.pk)
        stored.user = self.operator
        stored.save()
        assignment = self.grant("caf_lead", stored)
        self.assertFalse(LGPermissionUtil.has_role(self.user, self.profile, self.council, "caf_lead"))
        self.assertTrue(LGPermissionUtil.has_role(self.operator, stored, self.council, "caf_lead"))
        stale = UserProfile.objects.prefetch_related("role_assignments").get(pk=stored.pk)
        revoke_role(assignment.pk, self.operator)
        stored.delete()
        self.assertFalse(LGPermissionUtil.has_role(self.operator, stale, self.council, "caf_lead"))

    def test_grants_and_revocations_are_visible_despite_prefetch_and_do_not_change_write_authority(self):
        scope = self.user, self.profile, self.council
        with self.assertRaises(PermissionDenied):
            LGPermissionUtil.require_roles(*scope, ["caf_lead"], match="any")
        assignment = self.grant("caf_lead")
        LGPermissionUtil.require_roles(*scope, ["caf_lead"], match="any")
        cached = UserProfile.objects.prefetch_related("role_assignments").get(pk=self.profile.pk)
        with self.assertRaises(PermissionDenied):
            revoke_role(assignment.pk, self.user)
        with self.assertRaises(PermissionDenied):
            grant_role(self.profile.pk, UserRole.objects.get(code="collaborator").pk, self.user)
        with self.assertRaises(ValidationError):
            self.grant("approver")
        revoke_role(assignment.pk, self.operator)
        self.assertFalse(LGPermissionUtil.has_role(self.user, cached, self.council, "caf_lead"))
        history = UserProfileRole.history.filter(id=assignment.pk).order_by("history_id")
        self.assertEqual(list(history.values_list("history_type", flat=True)), ["+", "-"])

    def test_invalid_grants_outside_the_assignment_service_deny_the_entire_membership(self):
        self.grant("caf_lead")
        unknown = UserRole.objects.create(code="unapproved", role_name="Unknown", group="council")
        for role in (unknown, UserRole.objects.get(code="approver"), UserRole.objects.get(code="mhclg_super_user")):
            with self.subTest(code=role.code):
                invalid = UserProfileRole.objects.create(
                    user_profile=self.profile, organisation=self.council, user_role=role
                )
                self.assertFalse(LGPermissionUtil.has_role(self.user, self.profile, self.council, "caf_lead"))
                invalid.delete()

    def test_ineligible_single_assignment_denied_using_current_organisation_type(self):
        self.grant("caf_lead")
        Organisation.objects.filter(pk=self.council.pk).update(organisation_type="mhclg")
        self.assertFalse(LGPermissionUtil.has_role(self.user, self.profile, self.council, "caf_lead"))

    def test_view_enforces_both_get_and_post_without_relying_on_ui(self):
        self.grant("caf_lead")
        for method in ("get", "post"):
            request = self.request(method)
            with self.assertRaises(PermissionDenied):
                ExampleView.as_view()(request, organisation=self.council)
            view = ExampleView.as_view(role_match="any")
            self.assertEqual(view(request, organisation=self.council).status_code, 200)
            with self.assertRaises(PermissionDenied):
                view(request, organisation=self.other)
            with self.assertRaises(PermissionDenied):
                view(request)
        self.grant("collaborator")
        self.assertEqual(ExampleView.as_view()(self.request("post"), organisation=self.council).status_code, 200)
        with self.assertRaises(PermissionDenied):
            ExampleView.as_view(required_roles=())(self.request(), organisation=self.council)

    def test_view_refuses_foreign_cached_profile_and_redirects_anonymous_user(self):
        self.grant("caf_lead")
        request = self.request()
        request.current_profile = self.profile
        request.user = self.operator
        view = ExampleView.as_view(role_match="any", login_url="/login/")
        with self.assertRaises(PermissionDenied):
            view(request, organisation=self.council)
        request.user = AnonymousUser()
        self.assertEqual(view(request, organisation=self.council).status_code, 302)

    def test_template_uses_request_membership_and_same_rules_as_view(self):
        template = Template(
            "{% load lg_permissions %}"
            "{% lg_has_roles organisation roles match='any' as one %}"
            "{% lg_has_roles organisation roles as both %}"
            "{% if one %}one{% endif %}{% if both %}both{% endif %}"
        )
        context = Context({"organisation": self.council, "roles": ExampleView.required_roles})
        self.grant("caf_lead")
        self.assertEqual(template.render(context), "")
        context["request"] = self.request()
        self.assertEqual(template.render(context), "one")
        assignment = self.grant("collaborator")
        self.assertEqual(template.render(context), "oneboth")
        revoke_role(assignment.pk, self.operator)
        self.assertEqual(template.render(context), "one")
        context["organisation"] = self.other
        self.assertEqual(template.render(context), "")
        context["organisation"] = self.council
        context["request"].user = AnonymousUser()
        self.assertEqual(template.render(context), "")

    def test_lg_grant_does_not_change_existing_user_management_access(self):
        self.grant("caf_lead")
        self.assertTrue(LGPermissionUtil.has_role(self.user, self.profile, self.council, "caf_lead"))
        with self.assertRaises(PermissionDenied):
            UserProfilesView.as_view()(self.request())
        self.profile.role = "organisation_lead"
        self.profile.save()
        self.assertEqual(UserProfilesView.as_view()(self.request()).status_code, 200)
