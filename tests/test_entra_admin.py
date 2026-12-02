import time
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import BACKEND_SESSION_KEY, get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from freezegun import freeze_time

from webcaf.entra_admin import BACKEND
from webcaf.webcaf.models import EntraAdminIdentity

TENANT_ID = str(uuid4())
CLIENT_ID = str(uuid4())
CALLBACK_URI = "https://webcaf.example/admin/entra/callback/"


@override_settings(
    ENTRA_ADMIN_ENABLED=True,
    ENTRA_ADMIN_TENANT_ID=TENANT_ID,
    ENTRA_ADMIN_CLIENT_ID=CLIENT_ID,
    ENTRA_ADMIN_REDIRECT_URI=CALLBACK_URI,
    AUTHENTICATION_BACKENDS=[BACKEND, "django.contrib.auth.backends.ModelBackend"],
    SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
    ENABLED_2FA=False,
)
class EntraAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user("staff", is_staff=True)
        self.object_id = uuid4()
        provider = patch("webcaf.entra_admin.entra_client")
        self.msal = provider.start().return_value
        self.addCleanup(provider.stop)
        self.flow = {"auth_uri": "https://login.microsoftonline.com/authorize", "state": "state"}
        self.msal.initiate_auth_code_flow.return_value = self.flow
        signing_keys = patch("webcaf.entra_admin.entra_signing_keys")
        jwks = signing_keys.start().return_value
        self.addCleanup(signing_keys.stop)
        jwks.get_signing_key_from_jwt.return_value.key = self.signing_key.public_key()
        self.set_id_token()

    def set_id_token(self, *, signing_key=None, **overrides):
        claims = {
            "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
            "aud": CLIENT_ID,
            "exp": int(time.time()) + 300,
            "sub": "entra-subject",
            "tid": TENANT_ID,
            "oid": str(self.object_id),
        }
        claims.update(overrides)
        self.msal.acquire_token_by_auth_code_flow.return_value = {
            "id_token": jwt.encode(claims, signing_key or self.signing_key, algorithm="RS256"),
        }

    def start_login(self, **query):
        response = self.client.get(reverse("admin:login"), query)
        self.assertRedirects(response, self.flow["auth_uri"], fetch_redirect_response=False)
        self.msal.initiate_auth_code_flow.assert_called_once_with(scopes=[], redirect_uri=CALLBACK_URI)

    def callback(self, state="state"):
        return self.client.get(reverse("entra-admin-callback"), {"code": "test-code", "state": state})

    def test_linked_staff_user_gets_admin_access_with_django_permissions(self):
        identity = EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        self.start_login()
        self.assertRedirects(self.callback(), reverse("admin:index"))
        self.assertEqual(self.client.session[BACKEND_SESSION_KEY], BACKEND)
        self.assertEqual(self.client.get(reverse("admin:auth_user_add")).status_code, 403)

        identity.delete()
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    @override_settings(SSO_MODE="internal-access", LOGIN_URL="oidc_authentication_init")
    def test_entra_admin_session_cannot_authenticate_service_requests(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        self.start_login()
        self.assertRedirects(self.callback(), reverse("admin:index"))
        for path in ("/view-organisations/", "/my-account/"):
            with self.subTest(path=path):
                self.assertRedirects(
                    self.client.get(path), reverse("oidc_authentication_init"), fetch_redirect_response=False
                )
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_admin_deep_link_survives_sign_in(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        destination = reverse("admin:webcaf_review_changelist") + "?q=assessment"
        login_response = self.client.get(destination)
        self.assertEqual(login_response.status_code, 302)
        self.client.get(login_response.url)
        self.assertRedirects(self.callback(), destination, fetch_redirect_response=False)

    def test_unsafe_next_targets_fall_back_to_admin_index(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        for destination in ("//example.test/admin/", "/my-account/", "/admin/%2e%2e/my-account/"):
            with self.subTest(destination=destination):
                self.msal.reset_mock()
                self.start_login(next=destination)
                self.assertRedirects(self.callback(), reverse("admin:index"))
                self.client.logout()

    def test_unlinked_user_is_denied_without_creating_an_account(self):
        self.start_login()
        self.assertEqual(self.callback().status_code, 403)
        self.assertNotIn(BACKEND_SESSION_KEY, self.client.session)
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_wrong_state_is_denied_before_token_exchange_and_consumes_flow(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        self.start_login()
        self.assertEqual(self.callback(state="wrong-state").status_code, 403)
        self.assertEqual(self.callback().status_code, 403)
        self.msal.acquire_token_by_auth_code_flow.assert_not_called()
        self.assertNotIn(BACKEND_SESSION_KEY, self.client.session)

    def test_wrong_tenant_is_denied(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        self.set_id_token(tid=str(uuid4()))
        self.start_login()
        self.assertEqual(self.callback().status_code, 403)
        self.assertNotIn(BACKEND_SESSION_KEY, self.client.session)

    def test_inactive_or_non_staff_linked_users_are_denied(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        for is_active, is_staff in ((False, True), (True, False)):
            with self.subTest(is_active=is_active, is_staff=is_staff):
                self.user.is_active = is_active
                self.user.is_staff = is_staff
                self.user.save(update_fields=["is_active", "is_staff"])
                self.msal.reset_mock()
                self.start_login()
                self.assertEqual(self.callback().status_code, 403)
                self.assertNotIn(BACKEND_SESSION_KEY, self.client.session)

    def test_linked_staff_user_can_access_page_with_granted_permission(self):
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label="auth", codename="view_user"))
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        self.start_login()
        self.assertRedirects(self.callback(), reverse("admin:index"))
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 200)

    def test_disabled_rejects_existing_entra_session(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        self.start_login()
        self.assertRedirects(self.callback(), reverse("admin:index"))
        # Keep the backend registered to verify the explicit Admin permission guard.
        with self.settings(ENTRA_ADMIN_ENABLED=False):
            self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    def test_provider_failure_does_not_expose_error_details(self):
        self.start_login()
        self.msal.acquire_token_by_auth_code_flow.side_effect = Exception("sensitive provider response")
        with self.assertLogs("webcaf.entra_admin", "WARNING") as logs:
            response = self.callback()
        self.assertNotContains(response, "sensitive provider response", status_code=403)
        self.assertNotIn("sensitive provider response", " ".join(logs.output))
        self.assertNotIn(BACKEND_SESSION_KEY, self.client.session)

    def test_invalid_tokens_cannot_sign_in_a_linked_staff_user(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        for fields in (
            {"iss": "https://wrong-issuer.example"},
            {"aud": str(uuid4())},
            {"exp": int(time.time()) - 1},
            {"signing_key": rsa.generate_private_key(public_exponent=65537, key_size=2048)},
        ):
            with self.subTest(fields=fields):
                self.msal.reset_mock()
                self.set_id_token(**fields)
                self.start_login()
                self.assertEqual(self.callback().status_code, 403)
                self.assertNotIn(BACKEND_SESSION_KEY, self.client.session)

    def test_admin_session_expires_after_fifteen_minutes_of_inactivity(self):
        EntraAdminIdentity.objects.create(user=self.user, tenant_id=TENANT_ID, object_id=self.object_id)
        with freeze_time() as clock:
            self.start_login()
            self.assertRedirects(self.callback(), reverse("admin:index"))
            clock.tick(timedelta(minutes=14))
            self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
            clock.tick(timedelta(minutes=15))
            response = self.client.get(reverse("admin:index"), follow=True)
            self.assertRedirects(response, reverse("session-expired"))
            self.assertNotIn(BACKEND_SESSION_KEY, self.client.session)

    def test_password_backend_session_does_not_grant_admin_access(self):
        self.client.force_login(self.user, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)
        self.assertEqual(self.client.post(reverse("admin:login")).status_code, 405)

    @override_settings(ENTRA_ADMIN_ENABLED=False)
    def test_disabled_uses_existing_admin_login(self):
        self.assertEqual(self.client.get(reverse("admin:login")).status_code, 200)
        self.assertEqual(self.callback().status_code, 404)
        self.msal.initiate_auth_code_flow.assert_not_called()
