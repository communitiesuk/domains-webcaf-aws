"""
Regression tests for the boundary between Django Admin sign-in and frontend sign-in (CS-510).

A session made by the Django Admin password sign-in must not open protected frontend
pages, even when the account has a ``UserProfile``. Only a session made by the identity
provider backend of the active ``SSO_MODE`` may.

Admin sessions are made by posting to the real ``/admin/login/`` form, so the session
records the password backend exactly as it does in the browser. Provider sessions are
made with ``force_login`` and the provider backend named explicitly.
"""

import re

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY
from django.contrib.auth.models import User
from django.shortcuts import resolve_url
from django.test import Client, override_settings
from django.urls import URLResolver, get_resolver, resolve, reverse

from tests.test_views.base_view_test import BaseViewTest
from webcaf.webcaf.models import Organisation, UserProfile

PASSWORD = "cs510-Passw0rd!"  # pragma: allowlist secret
MODEL_BACKEND = "django.contrib.auth.backends.ModelBackend"
# The provider backend is first in AUTHENTICATION_BACKENDS in every SSO_MODE.
PROVIDER_BACKEND = settings.AUTHENTICATION_BACKENDS[0]

# Pages the organisation lead role may open once signed in through the provider.
LEAD_PAGES = ["my-account", "view-draft-assessments", "view-profiles", "create-new-profile"]

# The two frontend sign-in configurations WebCAF keeps: GDS Internal Access and GOV.UK One Login.
PROVIDER_CONFIGURATIONS = {
    "internal-access": {
        "SSO_MODE": "internal-access",
        "LOGIN_URL": "oidc_authentication_init",
        "ENABLED_2FA": False,
        # The OIDC backend reads its provider settings when it is created.
        "OIDC_RP_CLIENT_ID": "test-client",
        "OIDC_RP_CLIENT_SECRET": "test-secret",  # pragma: allowlist secret
        "OIDC_OP_AUTHORIZATION_ENDPOINT": "https://example.test/authorize",
        "OIDC_OP_TOKEN_ENDPOINT": "https://example.test/token",
        "OIDC_OP_USER_ENDPOINT": "https://example.test/userinfo",
        "OIDC_OP_JWKS_ENDPOINT": "https://example.test/jwks",
        "AUTHENTICATION_BACKENDS": (
            "webcaf.auth.OIDCBackend",
            "axes.backends.AxesStandaloneBackend",
            MODEL_BACKEND,
        ),
    },
    "one-login": {
        "SSO_MODE": "one-login",
        "LOGIN_URL": "one_login:login",
        "ENABLED_2FA": False,
        "AUTHENTICATION_BACKENDS": (
            "webcaf.auth.OneLoginBackend",
            "axes.backends.AxesStandaloneBackend",
            MODEL_BACKEND,
        ),
    },
}

# A confirmed "Add a user" submission.
NEW_PERSON = {
    "first_name": "New",
    "last_name": "Person",
    "email": "new.person@example.gov.uk",
    "role": "organisation_user",
    "action": "confirm",
}


class AdminSessionBoundaryTest(BaseViewTest):
    """Accounts and sign-in helpers shared by the test classes below."""

    test_organisation: Organisation

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.staff_user = User.objects.create_user(
            username="cs510-staff", email="cs510-staff@example.gov.uk", password=PASSWORD, is_staff=True
        )
        cls.superuser = User.objects.create_superuser(
            username="cs510-admin", email="cs510-admin@example.gov.uk", password=PASSWORD
        )

    def admin_sign_in(self, user: User) -> Client:
        """Sign in through the Django Admin password form and return the client."""
        client = Client()
        response = client.post(
            reverse("admin:login"), {"username": user.username, "password": PASSWORD, "next": reverse("admin:index")}
        )
        self.assertRedirects(response, reverse("admin:index"), fetch_redirect_response=False)
        self.assertEqual(client.session[BACKEND_SESSION_KEY], MODEL_BACKEND)
        return client

    def provider_sign_in(self, user: User) -> Client:
        """Return a client whose session was made by the identity provider backend."""
        client = Client()
        client.force_login(user, backend=PROVIDER_BACKEND)
        return client

    def give_lead_profile(self, user: User) -> UserProfile:
        return UserProfile.objects.create(
            access_status=UserProfile.AccessStatus.ACTIVE,
            user=user,
            organisation=self.test_organisation,
            role="organisation_lead",
        )

    def assert_sent_to_provider_sign_in(self, response):
        self.assertRedirects(response, resolve_url(settings.LOGIN_URL), fetch_redirect_response=False)


class TestAdminSessionRefused(AdminSessionBoundaryTest):
    """AC6: Django Admin authentication alone does not grant access to protected frontend functionality."""

    def test_staff_admin_session_with_a_profile_cannot_open_frontend_pages(self):
        self.give_lead_profile(self.staff_user)
        client = self.admin_sign_in(self.staff_user)

        for name in LEAD_PAGES:
            with self.subTest(page=name):
                self.assert_sent_to_provider_sign_in(client.get(reverse(name)))

    def test_staff_admin_session_with_a_profile_cannot_post_to_the_frontend(self):
        self.give_lead_profile(self.staff_user)
        client = self.admin_sign_in(self.staff_user)

        response = client.post(reverse("create-new-profile"), NEW_PERSON)

        self.assert_sent_to_provider_sign_in(response)
        self.assertFalse(User.objects.filter(email="new.person@example.gov.uk").exists())


class TestSuperuserCannotBypass(AdminSessionBoundaryTest):
    """AC6: a Django superuser cannot bypass the approved frontend authentication requirement."""

    def test_superuser_with_a_profile_cannot_open_frontend_pages(self):
        self.give_lead_profile(self.superuser)
        client = self.admin_sign_in(self.superuser)

        for name in LEAD_PAGES:
            with self.subTest(page=name):
                self.assert_sent_to_provider_sign_in(client.get(reverse(name)))

    def test_superuser_who_adds_their_own_profile_in_admin_cannot_open_the_frontend(self):
        client = self.admin_sign_in(self.superuser)

        response = client.post(
            reverse("admin:webcaf_userprofile_add"),
            {
                "user": self.superuser.pk,
                "organisation": self.test_organisation.pk,
                "role": "organisation_lead",
                "_save": "Save",
            },
        )

        self.assertRedirects(response, reverse("admin:webcaf_userprofile_changelist"), fetch_redirect_response=False)
        self.assertTrue(UserProfile.objects.filter(user=self.superuser, role="organisation_lead").exists())
        self.assert_sent_to_provider_sign_in(client.get(reverse("my-account")))


class TestRedirectsToProviderSignIn(AdminSessionBoundaryTest):
    """AC5: an Admin-only session is denied the frontend and sent to the provider sign-in."""

    def test_admin_session_with_a_profile_is_sent_to_the_provider_sign_in(self):
        self.give_lead_profile(self.staff_user)
        client = self.admin_sign_in(self.staff_user)

        for name in LEAD_PAGES:
            with self.subTest(page=name):
                self.assert_sent_to_provider_sign_in(client.get(reverse(name)))

    def test_admin_session_without_a_profile_is_sent_to_the_provider_sign_in(self):
        client = self.admin_sign_in(self.superuser)

        self.assert_sent_to_provider_sign_in(client.get(reverse("my-account")))


class TestEveryProtectedRouteAndMethod(AdminSessionBoundaryTest):
    """
    AC2: the boundary holds on every protected route and for every HTTP method, not only the sampled pages.

    The routes are read from the URL configuration, so a new route is covered without a change
    here. A route that is meant to be open without a frontend sign-in has to be added to the
    lists below, which makes opening one a deliberate change.
    """

    METHODS = ["get", "post", "put", "patch", "delete", "head", "options"]
    # Open to an administration session: Django Admin and the shared email one-time password page.
    ADMINISTRATION_PREFIXES = ("/admin/", "/verify-2fa-token/")
    # Open without any sign-in: the providers' sign-in addresses, sign-out and the public pages.
    PUBLIC_PREFIXES = (
        "/one-login/",
        "/oidc/",
        "/logout/",
        "/session-expired/",
        "/signed-out/",
        "/authentication-error/",
        "/public/",
        # These answer in JSON for a browser script. An administration session is told it
        # has no main-service session; see tests/test_inactivity_timeout.py (CS-867).
        "/session/status/",
        "/session/renew/",
    )
    PUBLIC_PATHS = ("/", "/review/", "/peer-review/", "/robots.txt", "/sitemap.xml")

    @staticmethod
    def all_routes(patterns=None, prefix=""):
        """Yield every route in the URL configuration with its parameters filled in."""
        for pattern in get_resolver().url_patterns if patterns is None else patterns:
            route = prefix + str(pattern.pattern)
            if isinstance(pattern, URLResolver):
                yield from TestEveryProtectedRouteAndMethod.all_routes(pattern.url_patterns, route)
            else:
                route = re.sub(r"<int:[^>]+>", "1", route)
                route = re.sub(r"<uuid:[^>]+>", "00000000-0000-0000-0000-000000000001", route)
                yield "/" + re.sub(r"<[^>]+>", "x", route)

    def protected_routes(self) -> list[str]:
        open_prefixes = self.ADMINISTRATION_PREFIXES + self.PUBLIC_PREFIXES
        routes = sorted(set(self.all_routes()))
        return [route for route in routes if not route.startswith(open_prefixes) and route not in self.PUBLIC_PATHS]

    def test_the_route_list_is_usable(self):
        """Guard the sweep itself: every route must resolve, and the list must not be empty."""
        routes = self.protected_routes()
        self.assertGreater(len(routes), 50)
        for route in routes:
            with self.subTest(route=route):
                resolve(route)

    def test_admin_session_is_sent_to_sign_in_on_every_protected_route_and_method(self):
        accounts = {"staff": self.staff_user, "superuser": self.superuser}
        for label, user in accounts.items():
            self.give_lead_profile(user)
            client = self.admin_sign_in(user)
            # A view that is reached by mistake may raise; report it as a route that was not redirected.
            client.raise_request_exception = False
            not_redirected = []
            for route in self.protected_routes():
                for method in self.METHODS:
                    response = getattr(client, method)(route)
                    if response.status_code != 302 or response.headers.get("Location") != resolve_url(
                        settings.LOGIN_URL
                    ):
                        not_redirected.append(f"{method.upper()} {route} -> {response.status_code}")
            with self.subTest(account=label):
                self.assertEqual(not_redirected, [])


class TestPublicPagesDoNotShowAnAdminSessionAsSignedIn(AdminSessionBoundaryTest):
    """
    A Django Admin session is not a frontend sign-in, so pages that need no sign-in show it the
    signed-out header: no menu, no Sign out button and no name or organisation.
    """

    PUBLIC_PAGES = ["/", "/public/help/", "/authentication-error/", "/no-such-page/"]
    SIGNED_IN_MARKERS = ["govuk-service-navigation__list", "webcaf-signed-in-as", "Sign out", "Go to your dashboard"]

    def test_admin_session_with_a_profile_sees_the_signed_out_header(self):
        self.give_lead_profile(self.staff_user)
        client = self.admin_sign_in(self.staff_user)

        for page in self.PUBLIC_PAGES:
            html = client.get(page).content.decode()
            for marker in [*self.SIGNED_IN_MARKERS, self.staff_user.email, self.test_organisation.name]:
                with self.subTest(page=page, marker=marker):
                    self.assertNotIn(marker, html)

    def test_provider_session_still_sees_the_signed_in_header(self):
        user = self.org_map[self.test_organisation.name]["users"]["organisation_lead"]
        client = self.provider_sign_in(user)

        for page in self.PUBLIC_PAGES:
            html = client.get(page).content.decode()
            for marker in ["govuk-service-navigation__list", "webcaf-signed-in-as", "Sign out"]:
                with self.subTest(page=page, marker=marker):
                    self.assertIn(marker, html)


class TestProviderSessionAllowed(AdminSessionBoundaryTest):
    """AC6: users authenticated through an approved identity provider can access authorised functionality."""

    def test_provider_session_opens_the_pages_its_role_allows(self):
        lead = self.org_map[self.organisation_name]["users"]["organisation_lead"]
        client = self.provider_sign_in(lead)

        for name in LEAD_PAGES:
            with self.subTest(page=name):
                self.assertEqual(client.get(reverse(name)).status_code, 200)

    def test_provider_session_can_add_a_user(self):
        """The same submission an Admin session is refused goes through for a provider session."""
        lead = self.org_map[self.organisation_name]["users"]["organisation_lead"]
        client = self.provider_sign_in(lead)

        response = client.post(reverse("create-new-profile"), NEW_PERSON)

        self.assertRedirects(response, reverse("view-profiles"), fetch_redirect_response=False)
        self.assertTrue(
            UserProfile.objects.filter(
                user__email=NEW_PERSON["email"], organisation=self.test_organisation, role="organisation_user"
            ).exists()
        )

    def test_unauthenticated_request_is_sent_to_the_provider_sign_in(self):
        self.assert_sent_to_provider_sign_in(Client().get(reverse("my-account")))


class TestEachProviderConfiguration(AdminSessionBoundaryTest):
    """AC2 and AC6: the boundary holds in Internal Access mode and in One Login mode."""

    def test_provider_session_is_accepted_in_each_configuration(self):
        lead = self.org_map[self.organisation_name]["users"]["organisation_lead"]

        for mode, overrides in PROVIDER_CONFIGURATIONS.items():
            with self.subTest(mode=mode), override_settings(**overrides):
                client = Client()
                client.force_login(lead, backend=overrides["AUTHENTICATION_BACKENDS"][0])

                self.assertEqual(client.get(reverse("my-account")).status_code, 200)

    def test_admin_session_is_sent_to_the_configured_sign_in_in_each_configuration(self):
        self.give_lead_profile(self.staff_user)
        self.give_lead_profile(self.superuser)

        for mode, overrides in PROVIDER_CONFIGURATIONS.items():
            for user in (self.staff_user, self.superuser):
                with self.subTest(mode=mode, user=user.username), override_settings(**overrides):
                    client = self.admin_sign_in(user)

                    response = client.get(reverse("my-account"))

                    self.assertRedirects(response, reverse(overrides["LOGIN_URL"]), fetch_redirect_response=False)


class TestRolesStillEnforced(AdminSessionBoundaryTest):
    """AC3 and AC6: organisation membership and role permissions remain enforced for provider sessions."""

    def test_role_without_permission_is_refused(self):
        client = self.provider_sign_in(self.test_user)  # organisation_user

        self.assertEqual(client.get(reverse("view-profiles")).status_code, 403)

    def test_another_persons_profile_in_the_session_is_not_honoured(self):
        """The CS-485 check: a profile id that belongs to someone else gives no access."""
        lead = self.org_map[self.organisation_name]["users"]["organisation_lead"]
        lead_profile = UserProfile.objects.get(user=lead, organisation=self.test_organisation)
        client = self.provider_sign_in(self.test_user)
        session = client.session
        session["current_profile_id"] = lead_profile.id
        session.save()

        self.assertEqual(client.get(reverse("view-profiles")).status_code, 403)

    def test_provider_user_without_a_profile_is_refused(self):
        user = User.objects.create_user(username="no-profile@example.gov.uk", email="no-profile@example.gov.uk")
        client = self.provider_sign_in(user)

        self.assertEqual(client.get(reverse("view-profiles")).status_code, 403)


class TestAdminSignInWorks(AdminSessionBoundaryTest):
    """AC4 and AC6: existing Django Admin authentication continues to function."""

    def test_superuser_signs_in_and_uses_admin(self):
        client = self.admin_sign_in(self.superuser)

        self.assertEqual(client.get(reverse("admin:index")).status_code, 200)
        self.assertEqual(client.get(reverse("admin:webcaf_userprofile_changelist")).status_code, 200)

    def test_staff_user_signs_in_to_admin(self):
        client = self.admin_sign_in(self.staff_user)

        self.assertEqual(client.get(reverse("admin:index")).status_code, 200)

    def test_admin_session_survives_being_refused_by_the_frontend(self):
        self.give_lead_profile(self.superuser)
        client = self.admin_sign_in(self.superuser)

        client.get(reverse("my-account"))

        self.assertEqual(client.get(reverse("admin:index")).status_code, 200)

    def test_non_staff_password_is_refused_by_admin(self):
        user = User.objects.create_user(
            username="cs510-plain@example.gov.uk", email="cs510-plain@example.gov.uk", password=PASSWORD
        )

        response = Client().post(reverse("admin:login"), {"username": user.username, "password": PASSWORD})

        self.assertEqual(response.status_code, 200)  # the sign-in form again, not a redirect into Admin
        self.assertNotIn(BACKEND_SESSION_KEY, response.client.session)
