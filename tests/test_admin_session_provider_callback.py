"""
Regression tests for a Django Admin session that follows the frontend sign-in redirect (CS-510).

A Django Admin session that asks for a protected frontend page is sent to the provider
sign-in. It is still signed in to Django Admin when the provider sends the browser back
to the callback. These tests run the real callback views, with only the calls to the
provider replaced, and check that:

- the Django Admin account's own email does not get a second, frontend account;
- a separate identity with an approved email can complete its first frontend sign-in;
- a failed sign-in leaves the Admin session signed in to Django Admin;
- a sign-in that resolves no frontend user ends on the error page and is not sent round
  to sign in again;
- signing in as an existing frontend account, and a first sign-in with no Admin session,
  still work.
"""

import base64
from unittest.mock import Mock, patch

from django.contrib.auth import BACKEND_SESSION_KEY, SESSION_KEY
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import include, path, reverse

from tests.test_views.base_view_test import BaseViewTest
from webcaf.auth import EMAIL_DOMAIN_REJECTED_SESSION_KEY
from webcaf.webcaf.models import AllowedEmailDomain, UserProfile
from webcaf.webcaf.views.internal_access import InternalAccessCallbackView

PASSWORD = "cs510-Passw0rd!"  # pragma: allowlist secret
MODEL_BACKEND = "django.contrib.auth.backends.ModelBackend"
ALLOWED_DOMAIN = "example.gov.uk"

# mozilla_django_oidc picks its callback class when its URLs are first imported, so the
# Internal Access tests name the callback view here, as tests/test_internal_access_flow.py does.
urlpatterns = [
    path("oidc/callback/", InternalAccessCallbackView.as_view()),
    path("", include("webcaf.urls")),
]

ONE_LOGIN_SETTINGS = {
    "SSO_MODE": "one-login",
    "LOGIN_URL": "one_login:login",
    "ENABLED_2FA": False,
    "GOV_UK_ONE_LOGIN_CLIENT_ID": "webcaf-test-client",
    "GOV_UK_ONE_LOGIN_CLIENT_SECRET": base64.b64encode(b"test-private-key").decode("ascii"),
    "GOV_UK_ONE_LOGIN_OPENID_CONFIG_URL": "https://example.com/.well-known/openid-configuration",
    "ALLOWED_HOSTS": ["localhost", "testserver"],
    "AUTHENTICATION_BACKENDS": (
        "webcaf.auth.OneLoginBackend",
        "axes.backends.AxesStandaloneBackend",
        MODEL_BACKEND,
    ),
}

INTERNAL_ACCESS_SETTINGS = {
    "ROOT_URLCONF": __name__,
    "SSO_MODE": "internal-access",
    "LOGIN_URL": "oidc_authentication_init",
    "ENABLED_2FA": False,
    "LOGIN_REDIRECT_URL": "/my-account/",
    "LOGIN_REDIRECT_URL_FAILURE": "/authentication-error/",
    "OIDC_RP_CLIENT_ID": "test-client",
    "OIDC_RP_CLIENT_SECRET": "test-secret",  # pragma: allowlist secret
    "OIDC_OP_AUTHORIZATION_ENDPOINT": "https://example.test/authorize",
    "OIDC_OP_TOKEN_ENDPOINT": "https://example.test/token",
    "OIDC_OP_USER_ENDPOINT": "https://example.test/userinfo",
    "OIDC_OP_JWKS_ENDPOINT": "https://example.test/jwks",
    "OIDC_CREATE_USER": True,
    "OIDC_STORE_ACCESS_TOKEN": True,
    "OIDC_STORE_ID_TOKEN": True,
    "AUTHENTICATION_BACKENDS": (
        "webcaf.auth.OIDCBackend",
        "axes.backends.AxesStandaloneBackend",
        MODEL_BACKEND,
    ),
}


class AdminSessionAtTheCallbackTest(BaseViewTest):
    """Accounts and helpers shared by the two provider configurations."""

    def setUp(self):
        cache.clear()
        AllowedEmailDomain.objects.get_or_create(domain=ALLOWED_DOMAIN)
        self.organisation = self.org_map["Big organisation"]["organisation"]
        self.frontend_user = self.org_map["Big organisation"]["users"]["organisation_lead"]

    def staff_with_a_profile(self, username: str, email: str) -> User:
        user = User.objects.create_user(username=username, email=email, password=PASSWORD, is_staff=True)
        UserProfile.objects.create(
            access_status=UserProfile.AccessStatus.ACTIVE,
            user=user,
            organisation=self.organisation,
            role="organisation_lead",
        )
        return user

    def admin_sign_in(self, user: User) -> Client:
        """Sign in through the Django Admin password form and return the client."""
        client = Client()
        response = client.post(
            reverse("admin:login"), {"username": user.username, "password": PASSWORD, "next": reverse("admin:index")}
        )
        self.assertRedirects(response, reverse("admin:index"), fetch_redirect_response=False)
        self.assertEqual(client.session[BACKEND_SESSION_KEY], MODEL_BACKEND)
        return client

    def accounts_with(self, email: str) -> int:
        return User.objects.filter(email__iexact=email).count()


@override_settings(**ONE_LOGIN_SETTINGS)
class TestOneLoginCallbackWithAnAdminSession(AdminSessionAtTheCallbackTest):
    """GOV.UK One Login returns to the callback while the browser is signed in to Django Admin."""

    def one_login_returns(self, client: Client, email: str):
        """Request the callback as though One Login had signed this email in."""
        session = client.session
        session["_one_login_token_oauth_state"] = "test-state"
        session.save()
        with (
            patch("govuk_onelogin_django.views.get_token", return_value={"access_token": "a", "id_token": "i"}),
            patch("webcaf.auth.get_client", return_value=Mock()),
            patch("webcaf.auth.has_valid_token", return_value=True),
            patch(
                "webcaf.auth.get_userinfo",
                return_value={"sub": "test-subject", "email": email, "email_verified": True},
            ),
        ):
            return client.get(reverse("one_login:callback"), {"code": "test-code", "state": "test-state"})

    def test_staff_email_does_not_get_a_second_account(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)
        self.assertRedirects(
            client.get(reverse("my-account")), reverse("one_login:login"), fetch_redirect_response=False
        )

        response = self.one_login_returns(client, staff.email)

        self.assertRedirects(response, reverse("authentication-error"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(staff.email), 1)

    def test_admin_session_is_kept_and_still_cannot_open_the_frontend(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)

        self.one_login_returns(client, staff.email)

        self.assertEqual(client.session[SESSION_KEY], str(staff.pk))
        self.assertEqual(client.get(reverse("admin:index")).status_code, 200)
        self.assertRedirects(
            client.get(reverse("my-account")), reverse("one_login:login"), fetch_redirect_response=False
        )

    def test_sign_in_that_resolves_no_user_ends_on_the_error_page(self):
        """Before the fix these were sent to my-account, refused there and sent to sign in again."""
        cases = {
            "username is the email": f"same@{ALLOWED_DOMAIN}",
            "email domain is not allowed": "someone@not-allowed.example.org",
        }
        for label, email in cases.items():
            with self.subTest(label):
                staff = self.staff_with_a_profile(email, email)
                client = self.admin_sign_in(staff)

                response = self.one_login_returns(client, email)

                self.assertRedirects(response, reverse("authentication-error"), fetch_redirect_response=False)
                self.assertEqual(self.accounts_with(email), 1)

    def test_admin_session_can_sign_in_as_an_existing_frontend_account(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)

        response = self.one_login_returns(client, self.frontend_user.email)

        self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
        self.assertEqual(client.session[SESSION_KEY], str(self.frontend_user.pk))
        self.assertEqual(client.session[BACKEND_SESSION_KEY], "webcaf.auth.OneLoginBackend")
        self.assertEqual(client.get(reverse("my-account")).status_code, 200)

    def test_first_sign_in_without_an_admin_session_still_makes_an_account(self):
        email = f"new.person@{ALLOWED_DOMAIN}"
        client = Client()

        response = self.one_login_returns(client, email)

        self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(email), 1)
        self.assertEqual(client.session[BACKEND_SESSION_KEY], "webcaf.auth.OneLoginBackend")

    def test_admin_session_can_complete_a_first_sign_in_with_a_separate_identity(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)
        email = f"new.person@{ALLOWED_DOMAIN}"

        response = self.one_login_returns(client, email)

        self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
        new_user = User.objects.get(email=email)
        self.assertFalse(new_user.is_staff)
        self.assertEqual(client.session[SESSION_KEY], str(new_user.pk))
        self.assertEqual(client.session[BACKEND_SESSION_KEY], "webcaf.auth.OneLoginBackend")
        # The staff account is untouched and the browser is no longer signed in to Django Admin.
        self.assertEqual(self.accounts_with(staff.email), 1)
        self.assertRedirects(
            client.get(reverse("admin:index")),
            f"{reverse('admin:login')}?next={reverse('admin:index')}",
            fetch_redirect_response=False,
        )

    def test_separate_identity_with_an_email_that_is_not_allowed_is_refused(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)
        email = "someone@not-allowed.example.org"

        response = self.one_login_returns(client, email)

        self.assertRedirects(response, reverse("authentication-error"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(email), 0)
        self.assertTrue(client.session[EMAIL_DOMAIN_REJECTED_SESSION_KEY])
        self.assertEqual(client.session[SESSION_KEY], str(staff.pk))
        self.assertEqual(client.get(reverse("admin:index")).status_code, 200)

    def test_own_email_in_another_letter_case_does_not_get_a_second_account(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)

        response = self.one_login_returns(client, staff.email.upper())

        self.assertRedirects(response, reverse("authentication-error"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(staff.email), 1)
        self.assertNotIn(EMAIL_DOMAIN_REJECTED_SESSION_KEY, client.session)

    def test_admin_password_sign_in_does_not_run_the_one_login_backend(self):
        """
        A browser can still hold a One Login token from an earlier sign-in attempt. The Admin
        password sign-in must not act on it: before the fix it could mark the session as
        "email domain not approved", and the error page then showed the wrong message.
        """
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = Client()

        with (
            patch("webcaf.auth.get_client", return_value=Mock()) as get_client,
            patch("webcaf.auth.has_valid_token", return_value=True),
            patch(
                "webcaf.auth.get_userinfo",
                return_value={
                    "sub": "test-subject",
                    "email": "someone@not-allowed.example.org",
                    "email_verified": True,
                },
            ),
        ):
            response = client.post(
                reverse("admin:login"),
                {"username": staff.username, "password": PASSWORD, "next": reverse("admin:index")},
            )

        self.assertRedirects(response, reverse("admin:index"), fetch_redirect_response=False)
        get_client.assert_not_called()
        self.assertNotIn(EMAIL_DOMAIN_REJECTED_SESSION_KEY, client.session)


@override_settings(**INTERNAL_ACCESS_SETTINGS)
class TestInternalAccessCallbackWithAnAdminSession(AdminSessionAtTheCallbackTest):
    """GDS Internal Access returns to the callback while the browser is signed in to Django Admin."""

    def internal_access_returns(self, client: Client, email: str):
        """Request the callback as though Internal Access had signed this email in."""
        session = client.session
        session["oidc_states"] = {"test-state": {"nonce": "test-nonce"}}
        session.save()
        with (
            patch("webcaf.auth.OIDCBackend.get_token", return_value={"access_token": "a", "id_token": "i"}),
            patch("webcaf.auth.OIDCBackend.verify_token", return_value={"sub": "test-subject"}),
            patch(
                "webcaf.auth.OIDCBackend.get_userinfo",
                return_value={"email": email, "given_name": "Test", "family_name": "Person"},
            ),
        ):
            return client.get("/oidc/callback/", {"code": "test-code", "state": "test-state"})

    def test_staff_email_does_not_get_a_second_account(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)
        self.assertRedirects(
            client.get(reverse("my-account")), reverse("oidc_authentication_init"), fetch_redirect_response=False
        )

        response = self.internal_access_returns(client, staff.email)

        self.assertRedirects(response, reverse("authentication-error"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(staff.email), 1)

    def test_admin_session_is_kept_and_still_cannot_open_the_frontend(self):
        """Before this change a failed Internal Access sign-in also signed the browser out of Django Admin."""
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)

        self.internal_access_returns(client, staff.email)

        self.assertEqual(client.session[SESSION_KEY], str(staff.pk))
        self.assertEqual(client.get(reverse("admin:index")).status_code, 200)
        self.assertRedirects(
            client.get(reverse("my-account")), reverse("oidc_authentication_init"), fetch_redirect_response=False
        )

    def test_admin_session_can_sign_in_as_an_existing_frontend_account(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)

        response = self.internal_access_returns(client, self.frontend_user.email)

        self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
        self.assertEqual(client.session[SESSION_KEY], str(self.frontend_user.pk))
        self.assertEqual(client.session[BACKEND_SESSION_KEY], "webcaf.auth.OIDCBackend")
        self.assertEqual(client.get(reverse("my-account")).status_code, 200)

    def test_first_sign_in_without_an_admin_session_still_makes_an_account(self):
        email = f"new.person@{ALLOWED_DOMAIN}"
        client = Client()

        response = self.internal_access_returns(client, email)

        self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(email), 1)
        self.assertEqual(client.session[BACKEND_SESSION_KEY], "webcaf.auth.OIDCBackend")

    def test_admin_session_can_complete_a_first_sign_in_with_a_separate_identity(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)
        email = f"new.person@{ALLOWED_DOMAIN}"

        response = self.internal_access_returns(client, email)

        self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
        new_user = User.objects.get(email=email)
        self.assertFalse(new_user.is_staff)
        self.assertEqual(client.session[SESSION_KEY], str(new_user.pk))
        self.assertEqual(client.session[BACKEND_SESSION_KEY], "webcaf.auth.OIDCBackend")
        # The staff account is untouched and the browser is no longer signed in to Django Admin.
        self.assertEqual(self.accounts_with(staff.email), 1)
        self.assertRedirects(
            client.get(reverse("admin:index")),
            f"{reverse('admin:login')}?next={reverse('admin:index')}",
            fetch_redirect_response=False,
        )

    def test_separate_identity_with_an_email_that_is_not_allowed_is_refused(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)
        email = "someone@not-allowed.example.org"

        response = self.internal_access_returns(client, email)

        self.assertRedirects(response, reverse("authentication-error"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(email), 0)
        self.assertTrue(client.session[EMAIL_DOMAIN_REJECTED_SESSION_KEY])
        self.assertEqual(client.session[SESSION_KEY], str(staff.pk))
        self.assertEqual(client.get(reverse("admin:index")).status_code, 200)

    def test_own_email_in_another_letter_case_does_not_get_a_second_account(self):
        staff = self.staff_with_a_profile("cs510-staff", f"cs510-staff@{ALLOWED_DOMAIN}")
        client = self.admin_sign_in(staff)

        response = self.internal_access_returns(client, staff.email.upper())

        self.assertRedirects(response, reverse("authentication-error"), fetch_redirect_response=False)
        self.assertEqual(self.accounts_with(staff.email), 1)
        self.assertNotIn(EMAIL_DOMAIN_REJECTED_SESSION_KEY, client.session)
