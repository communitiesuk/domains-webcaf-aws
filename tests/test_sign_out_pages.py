import re
import time
from unittest.mock import patch
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.sessions.backends.cache import SessionStore
from django.test import Client, override_settings
from django.urls import reverse

from tests.test_views.base_view_test import BaseViewTest
from webcaf.webcaf.models import Assessment, System, UserProfile
from webcaf.webcaf.views.general import TIMED_OUT_SESSION_KEY

BUTTON = (
    '<a href="{url}" role="button" draggable="false" class="govuk-button govuk-!-font-weight-bold" '
    'data-module="govuk-button">Sign in again</a>'
)


class SignOutPagesTestCase(BaseViewTest):
    def setUp(self):
        self.client = Client()

    def sign_in(self, client=None, profile=None):
        client = client or self.client
        profile = profile or self.user_profile
        client.force_login(profile.user)
        session = client.session
        session["current_profile_id"] = profile.id
        session.save()
        return client

    def main_content(self, response):
        return re.search(r"<main\b[^>]*>(.*?)</main>", response.content.decode(), re.S).group(1)

    def paragraphs(self, response):
        return [" ".join(text.split()) for text in re.findall(r"<p[^>]*>(.*?)</p>", self.main_content(response), re.S)]


class SignedOutPageTest(SignOutPagesTestCase):
    def test_page_opens_without_a_session(self):
        response = self.client.get(reverse("signed-out"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "signed-out.html")
        self.assertContains(response, '<h1 class="govuk-heading-l">You have signed out</h1>', html=True)
        self.assertEqual(self.paragraphs(response), ["Anything you saved has been kept."])
        self.assertNotContains(response, "govuk-service-navigation__list")

    def test_sign_in_again_starts_the_configured_sign_in_not_the_start_page(self):
        response = self.client.get(reverse("signed-out"))

        self.assertContains(response, BUTTON.format(url=reverse(settings.LOGIN_URL)), html=True)
        self.assertNotIn(f'href="{reverse("index")}"', self.main_content(response))

    def test_sign_in_again_follows_the_configured_provider(self):
        # A route that is no provider's default, so a hard-coded sign-in link fails here.
        self.assertNotEqual(settings.LOGIN_URL, "help")
        with override_settings(LOGIN_URL="help"):
            response = self.client.get(reverse("signed-out"))

        self.assertContains(response, BUTTON.format(url=reverse("help")), html=True)

    def test_signed_in_person_is_sent_to_their_dashboard(self):
        self.sign_in()

        response = self.client.get(reverse("signed-out"))

        self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
        self.assertIn("_auth_user_id", self.client.session)

    def test_signed_in_staff_are_sent_to_django_admin(self):
        staff = User.objects.create_user("staff", "staff@example.gov.uk", is_staff=True)
        self.client.force_login(staff)

        response = self.client.get(reverse("signed-out"))

        self.assertRedirects(response, reverse("admin:index"), fetch_redirect_response=False)
        self.assertIn("_auth_user_id", self.client.session)

    def test_page_is_not_cached(self):
        response = self.client.get(reverse("signed-out"))

        self.assertIn("no-store", response["Cache-Control"])


class ManualSignOutJourneyTest(SignOutPagesTestCase):
    """AC1: Sign out ends the session, starts the provider sign-out and leads to the confirmation page."""

    def assert_confirmation_page(self, response):
        self.assertTemplateUsed(response, "signed-out.html")
        self.assertContains(response, '<h1 class="govuk-heading-l">You have signed out</h1>', html=True)
        self.assertEqual(self.paragraphs(response), ["Anything you saved has been kept."])
        self.assertContains(response, BUTTON.format(url=reverse(settings.LOGIN_URL)), html=True)
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(
        SSO_MODE="internal-access",
        OIDC_OP_LOGOUT_ENDPOINT="https://example.test/sign-out",
        OIDC_RP_CLIENT_ID="internal-access-client",
    )
    def test_manual_sign_out_with_internal_access_leads_to_the_confirmation_page(self):
        self.sign_in()

        response = self.client.post(reverse("logout"))

        # The browser leaves for Internal Access sign-out and the WebCAF session has ended.
        self.assertEqual(response.url, "https://example.test/sign-out?to_client=internal-access-client")
        self.assertNotIn("_auth_user_id", self.client.session)

        # Internal Access returns to the registered app_url, the start page address.
        response = self.client.get(reverse("index"))
        self.assertRedirects(response, reverse("signed-out"), fetch_redirect_response=False)
        self.assertEqual(response.content, b"")
        self.assert_confirmation_page(self.client.get(response.url))

    @override_settings(SSO_MODE="dex", OIDC_OP_LOGOUT_ENDPOINT="")
    def test_manual_sign_out_without_a_provider_goes_straight_to_the_confirmation_page(self):
        self.sign_in()

        response = self.client.post(reverse("logout"), follow=True)

        self.assertRedirects(response, reverse("signed-out"))
        self.assert_confirmation_page(response)

    @override_settings(
        SSO_MODE="internal-access",
        OIDC_OP_LOGOUT_ENDPOINT="https://example.test/sign-out",
        OIDC_RP_CLIENT_ID="internal-access-client",
    )
    def test_manual_sign_out_confirmation_is_shown_once_then_the_start_page_returns(self):
        self.sign_in()
        self.client.post(reverse("logout"))
        self.client.get(reverse("index"))

        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "index.html")

    @override_settings(
        SSO_MODE="internal-access",
        OIDC_OP_LOGOUT_ENDPOINT="https://example.test/sign-out",
        OIDC_RP_CLIENT_ID="internal-access-client",
    )
    def test_manual_sign_out_marker_is_ignored_after_five_minutes(self):
        self.sign_in()
        self.client.post(reverse("logout"))
        session = self.client.session
        session["signed_out_at"] = time.time() - 301
        session.save()

        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "index.html")

    @override_settings(
        SSO_MODE="internal-access",
        OIDC_OP_LOGOUT_ENDPOINT="https://example.test/sign-out",
        OIDC_RP_CLIENT_ID="internal-access-client",
    )
    def test_manual_sign_out_marker_does_not_affect_someone_who_signed_in_again(self):
        self.sign_in()
        self.client.post(reverse("logout"))
        self.client.force_login(self.test_user)

        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("signed_out_at", self.client.session)

    def test_start_page_is_unchanged_for_a_first_visit(self):
        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "index.html")


@override_settings(SSO_MODE="dex", OIDC_OP_LOGOUT_ENDPOINT="")
class AutomaticSignOutPageTest(SignOutPagesTestCase):
    def test_page_opens_without_a_session(self):
        response = self.client.get(reverse("session-expired"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1 class="govuk-heading-l">You have been signed out</h1>', html=True)
        self.assertEqual(
            self.paragraphs(response),
            [
                "To protect your council's information, we sign you out after a period of inactivity.",
                "Anything you saved has been kept. Anything you were part-way through typing has not.",
            ],
        )
        self.assertContains(response, BUTTON.format(url=reverse(settings.LOGIN_URL)), html=True)

    def test_old_govassure_content_is_gone(self):
        main = self.main_content(self.client.get(reverse("session-expired")))

        for old in ("Your session has ended", "90 minutes", "We have deleted your responses", "Continue"):
            self.assertNotIn(old, main)
        self.assertNotIn(f'href="{reverse("index")}"', main)
        self.assertNotIn(f'href="{reverse("my-account")}"', main)

    @override_settings(USER_IDLE_TIMEOUT=0.2)
    def test_expired_session_shows_the_page_and_ends_the_session(self):
        self.sign_in()
        self.assertEqual(self.client.get(reverse("my-account")).status_code, 200)

        time.sleep(0.3)
        response = self.client.get(reverse("my-account"), follow=True)

        self.assertRedirects(response, reverse("session-expired"))
        self.assertContains(response, "You have been signed out")
        self.assertContains(response, BUTTON.format(url=reverse(settings.LOGIN_URL)), html=True)
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(USER_IDLE_TIMEOUT=0.2)
    def test_returning_to_the_start_page_after_expiry_shows_the_page(self):
        self.sign_in()
        self.client.get(reverse("my-account"))

        time.sleep(0.3)
        response = self.client.get(reverse("index"), follow=True)

        self.assertRedirects(response, reverse("session-expired"))
        self.assertContains(response, "You have been signed out")
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(ADMIN_IDLE_TIMEOUT=0.2)
    def test_staff_return_through_django_admin(self):
        staff = User.objects.create_user("staff", "staff@example.gov.uk", is_staff=True)
        self.client.force_login(staff)
        self.client.get(reverse("admin:index"))

        time.sleep(0.3)
        response = self.client.get(reverse("admin:index"), follow=True)

        self.assertContains(response, BUTTON.format(url=reverse("admin:index")), html=True)
        self.assertNotIn("_auth_user_id", self.client.session)


@override_settings(
    SSO_MODE="internal-access",
    OIDC_OP_LOGOUT_ENDPOINT="https://example.test/sign-out",
    OIDC_RP_CLIENT_ID="internal-access-client",
    USER_IDLE_TIMEOUT=0.2,
    ADMIN_IDLE_TIMEOUT=0.2,
)
class AutomaticSignOutEndsProviderSessionTest(SignOutPagesTestCase):
    """AC2: automatic sign-out also ends the Internal Access session, so the next sign-in is fresh."""

    PROVIDER_SIGN_OUT = "https://example.test/sign-out?to_client=internal-access-client"

    def expire_session(self):
        self.sign_in()
        self.client.get(reverse("my-account"))
        time.sleep(0.3)
        response = self.client.get(reverse("my-account"))
        self.assertRedirects(response, reverse("session-expired"), fetch_redirect_response=False)
        return self.client.get(response.url)

    def test_automatic_sign_out_ends_the_provider_session_then_shows_the_page(self):
        response = self.expire_session()

        # The browser leaves for Internal Access sign-out and the WebCAF session has ended.
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.PROVIDER_SIGN_OUT)
        self.assertNotIn("_auth_user_id", self.client.session)

        # Internal Access returns to the start page address, which shows the automatic page.
        response = self.client.get(reverse("index"))
        self.assertRedirects(response, reverse("session-expired"), fetch_redirect_response=False)
        self.assertEqual(response.content, b"")
        response = self.client.get(response.url)
        self.assertTemplateUsed(response, "session-timeout.html")
        self.assertContains(response, "You have been signed out")
        self.assertContains(response, BUTTON.format(url=reverse(settings.LOGIN_URL)), html=True)

    def test_automatic_sign_out_page_is_shown_once_then_the_start_page_returns(self):
        self.expire_session()
        self.client.get(reverse("index"))

        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "index.html")

    def test_automatic_sign_out_marker_is_ignored_after_five_minutes(self):
        self.expire_session()
        session = self.client.session
        session["timed_out_at"] = time.time() - 301
        session.save()

        response = self.client.get(reverse("index"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "index.html")

    def test_automatic_sign_out_does_not_send_staff_to_the_provider(self):
        staff = User.objects.create_user("staff", "staff@example.gov.uk", is_staff=True)
        self.client.force_login(staff)
        self.client.get(reverse("admin:index"))

        time.sleep(0.3)
        response = self.client.get(reverse("admin:index"), follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, BUTTON.format(url=reverse("admin:index")), html=True)

    def test_sign_in_again_after_automatic_sign_out_starts_sign_in_not_the_start_page(self):
        self.expire_session()
        page = self.client.get(reverse("index"), follow=True)
        self.assertContains(page, BUTTON.format(url=reverse(settings.LOGIN_URL)), html=True)

        response = self.client.get(reverse(settings.LOGIN_URL))

        # The link leaves for sign-in without rendering the start page on the way.
        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(urlsplit(response.url).path, reverse("index"))
        # A completed sign-in is sent to LOGIN_REDIRECT_URL, which is the dashboard.
        self.assertEqual(settings.LOGIN_REDIRECT_URL, reverse("my-account"))

    @override_settings(USER_IDLE_TIMEOUT=3600)
    def test_active_session_opening_the_page_is_not_signed_out(self):
        self.sign_in()
        self.assertEqual(self.client.get(reverse("my-account")).status_code, 200)

        for method in (self.client.get, self.client.post):
            with self.subTest(method=method.__name__):
                response = method(reverse("session-expired"))

                self.assertRedirects(response, reverse("my-account"), fetch_redirect_response=False)
                self.assertIn("_auth_user_id", self.client.session)
                self.assertNotIn(TIMED_OUT_SESSION_KEY, self.client.session)

    @override_settings(ADMIN_IDLE_TIMEOUT=3600)
    def test_active_staff_session_opening_the_page_is_not_signed_out(self):
        staff = User.objects.create_user("staff", "staff@example.gov.uk", is_staff=True)
        self.client.force_login(staff)
        self.client.get(reverse("admin:index"))

        response = self.client.get(reverse("session-expired"))

        self.assertRedirects(response, reverse("admin:index"), fetch_redirect_response=False)
        self.assertIn("_auth_user_id", self.client.session)


@override_settings(SSO_MODE="one-login", USER_IDLE_TIMEOUT=0.2)
class ProviderFailureStillEndsTheSessionTest(SignOutPagesTestCase):
    """The WebCAF session ends even when the provider sign-out address cannot be built."""

    def test_automatic_sign_out_ends_the_session_when_the_provider_fails(self):
        self.sign_in()
        self.client.get(reverse("my-account"))
        old_key = self.client.session.session_key
        time.sleep(0.3)

        for error in (TypeError, RuntimeError, KeyError):
            with self.subTest(error=error.__name__):
                with patch("webcaf.webcaf.views.general.get_one_login_logout_url", side_effect=error):
                    response = self.client.get(reverse("session-expired"))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "You have been signed out")
                self.assertNotIn("_auth_user_id", self.client.session)
                self.assertFalse(self.client.session.exists(old_key))

    def test_manual_sign_out_ends_the_session_when_the_provider_fails(self):
        self.sign_in()
        self.client.get(reverse("my-account"))

        with patch("webcaf.webcaf.views.general.get_one_login_logout_url", side_effect=TypeError):
            response = self.client.post(reverse("logout"))

        self.assertRedirects(response, reverse("signed-out"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)


@override_settings(SSO_MODE="dex", OIDC_OP_LOGOUT_ENDPOINT="")
class PreviousSessionRefusedTest(SignOutPagesTestCase):
    """AC4: the session that was signed out cannot be used again."""

    def stale_client(self, session_key):
        stale = Client()
        stale.cookies[settings.SESSION_COOKIE_NAME] = session_key
        return stale

    def replay(self, session_key):
        return self.stale_client(session_key).get(reverse("my-account"))

    def create_system(self, client, name):
        """An authenticated operation: a cyber advisor adds a system."""
        return client.post(
            reverse("create-new-system"),
            data={
                "action": "confirm",
                "name": name,
                "system_type": System.SYSTEM_TYPES[0][0],
                "last_assessed": System.ASSESSED_CHOICES[0][0],
                "system_owner": [System.OWNER_TYPES[0][0]],
                "hosting_type": [System.HOSTING_TYPES[0][0]],
                "corporate_services": [System.CORPORATE_SERVICES[0][0]],
            },
        )

    def sign_in_as_cyber_advisor(self):
        profile = UserProfile.objects.get(role="cyber_advisor", organisation=self.test_organisation)
        self.sign_in(profile=profile)
        return self.client.session.session_key

    def assert_sent_to_sign_in(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, reverse(settings.LOGIN_URL))

    def assert_refused_after_timeout(self, response):
        """
        Refused, and never signed in. For the first minute a cookie of a timed-out session is
        sent to the automatic sign-out page, as another tab would be (CS-867); after that to sign-in.
        """
        self.assertEqual(response.status_code, 302)
        self.assertIn(urlsplit(response.url).path, (reverse("session-expired"), reverse(settings.LOGIN_URL)))

    def test_previous_session_refused_after_signing_out(self):
        self.sign_in()
        old_key = self.client.session.session_key
        self.assertEqual(self.replay(old_key).status_code, 200)

        self.client.post(reverse("logout"))

        self.assert_sent_to_sign_in(self.replay(old_key))
        self.assert_sent_to_sign_in(self.client.get(reverse("my-account")))

    @override_settings(USER_IDLE_TIMEOUT=0.2)
    def test_previous_session_refused_after_timeout(self):
        self.sign_in()
        old_key = self.client.session.session_key
        self.client.get(reverse("my-account"))

        time.sleep(0.3)
        self.client.get(reverse("my-account"), follow=True)

        self.assert_refused_after_timeout(self.replay(old_key))
        self.assertFalse(SessionStore().exists(old_key))
        self.assert_sent_to_sign_in(self.client.get(reverse("my-account")))

    @override_settings(USER_IDLE_TIMEOUT=0.2)
    def test_previous_session_refused_once_idle_before_the_page_is_visited(self):
        """A copied session cookie is refused once idle, even if the browser never loads the sign-out page."""
        self.sign_in()
        old_key = self.client.session.session_key
        self.client.get(reverse("my-account"))

        time.sleep(0.3)

        response = self.replay(old_key)
        self.assertRedirects(response, reverse("session-expired"), fetch_redirect_response=False)

    @override_settings(USER_IDLE_TIMEOUT=0.2)
    @patch("webcaf.session.time")
    def test_previous_session_stays_refused_when_the_sign_out_page_is_never_visited(self, clock):
        """The first refused request ends the session, so an idle session cannot come back to life."""
        clock.time.return_value = time.time()
        old_key = self.sign_in_as_cyber_advisor()
        # While active, the session opens a page and can perform the operation.
        self.assertEqual(self.replay(old_key).status_code, 200)
        self.create_system(self.stale_client(old_key), "Added while active")
        self.assertTrue(System.objects.filter(name="Added while active").exists())

        # Advance the session clock only after the authenticated operation succeeds.
        clock.time.return_value += 0.3

        # The browser never follows the redirect; the same cookie keeps being used.
        expired = reverse("session-expired")
        self.assertRedirects(self.replay(old_key), expired, fetch_redirect_response=False)
        # That refusal ended the session (CS-867): it is gone from the store, not only idle.
        self.assertFalse(SessionStore().exists(old_key))
        for _ in range(3):
            self.assert_refused_after_timeout(self.replay(old_key))
            self.assertFalse(SessionStore().exists(old_key))
        start_page = self.stale_client(old_key)
        start_page.get("/")
        self.assertNotIn("_auth_user_id", start_page.session)
        response = self.create_system(self.stale_client(old_key), "Added with an idle session")
        self.assert_sent_to_sign_in(response)

        self.assertFalse(System.objects.filter(name="Added with an idle session").exists())
        self.assert_refused_after_timeout(self.replay(old_key))

    def test_previous_session_cannot_perform_an_operation_after_signing_out(self):
        old_key = self.sign_in_as_cyber_advisor()
        self.create_system(self.stale_client(old_key), "Added while signed in")
        self.assertTrue(System.objects.filter(name="Added while signed in").exists())

        self.client.post(reverse("logout"))
        response = self.create_system(self.stale_client(old_key), "Added after signing out")

        self.assert_sent_to_sign_in(response)
        self.assertFalse(System.objects.filter(name="Added after signing out").exists())

    @override_settings(USER_IDLE_TIMEOUT=0.2)
    def test_previous_session_cannot_perform_an_operation_after_timeout(self):
        old_key = self.sign_in_as_cyber_advisor()
        self.client.get(reverse("my-account"))

        time.sleep(0.3)
        response = self.create_system(self.stale_client(old_key), "Added after timeout")

        self.assertRedirects(response, reverse("session-expired"), fetch_redirect_response=False)
        self.assertFalse(System.objects.filter(name="Added after timeout").exists())

        # Once the sign-out page has been shown, the old session is gone altogether.
        self.client.get(reverse("session-expired"))
        self.assert_sent_to_sign_in(self.create_system(self.stale_client(old_key), "Added after timeout"))
        self.assertFalse(System.objects.filter(name="Added after timeout").exists())


@override_settings(SSO_MODE="dex", OIDC_OP_LOGOUT_ENDPOINT="")
class SavedWorkKeptTest(SignOutPagesTestCase):
    """AC6: saved work is still there after signing out and in again."""

    def setUp(self):
        super().setUp()
        self.assessment = Assessment.objects.create(
            system=self.test_system,
            status="draft",
            assessment_period="2026/27",
            review_type="independent",
            assessments_data={"A1.a": {"confirmation": {"outcome_status": "Achieved"}}},
        )
        self.assessment.refresh_from_db()

    def assert_saved_work_is_unchanged(self):
        saved = Assessment.objects.get(pk=self.assessment.pk)
        self.assertEqual(saved.status, "draft")
        self.assertEqual(saved.assessments_data, self.assessment.assessments_data)
        self.assertEqual(saved.last_updated, self.assessment.last_updated)

    def assert_saved_work_is_available(self):
        """The person can find and open the draft they saved before signing out."""
        edit_url = reverse("edit-draft-assessment", kwargs={"assessment_id": self.assessment.pk})
        self.assertContains(self.client.get(reverse("view-draft-assessments")), f'href="{edit_url}"')
        self.assertEqual(self.client.get(edit_url).status_code, 200)

    def test_saved_work_kept_after_signing_out(self):
        self.sign_in()
        self.client.post(reverse("logout"))

        self.sign_in()

        self.assert_saved_work_is_available()
        self.assert_saved_work_is_unchanged()

    @override_settings(USER_IDLE_TIMEOUT=0.2)
    def test_saved_work_kept_after_timeout(self):
        self.sign_in()
        self.client.get(reverse("my-account"))
        time.sleep(0.3)
        self.client.get(reverse("my-account"), follow=True)

        self.sign_in()

        self.assert_saved_work_is_available()
        self.assert_saved_work_is_unchanged()
