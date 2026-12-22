"""
CS-867: server-side inactivity timeout, warning settings and session renewal.

Time is moved by patching the clock in webcaf.session, so each test is exact at its boundary.
"""

import os
import re
import subprocess
import sys
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, override_settings
from django.urls import reverse

from tests.test_views.base_view_test import BaseViewTest
from webcaf.session import LAST_ACTIVITY_SESSION_KEY, PENDING_SIGN_OUT_SESSION_KEY
from webcaf.session_store import SessionStore
from webcaf.webcaf.models import Assessment, System, UserProfile

START = 1_800_000_000.0
TIMEOUT = 15 * 60
WARNING = 2 * 60


@override_settings(USER_IDLE_TIMEOUT=TIMEOUT, USER_IDLE_WARNING=WARNING, ADMIN_IDLE_TIMEOUT=90 * 60)
class InactivityTestCase(BaseViewTest):
    def setUp(self):
        self.client = Client()
        clock = patch("webcaf.session.time.time", return_value=START)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.page = reverse("my-account")
        self.status = reverse("session-status")
        self.renew = reverse("session-renew")
        self.expired = reverse("session-expired")

    def at(self, seconds):
        """Move the clock to this many seconds after the start."""
        self.clock.return_value = START + seconds

    def sign_in(self, client=None, profile=None):
        client = client or self.client
        profile = profile or self.user_profile
        client.force_login(profile.user)
        session = client.session
        session["current_profile_id"] = profile.id
        session.save()
        # The first page starts the timeout.
        self.assertEqual(client.get(self.page).status_code, 200)
        return client

    def signed_in(self, client=None):
        return "_auth_user_id" in (client or self.client).session

    def copy_of(self, session_key):
        """A fresh client holding a copied session cookie, as a stale tab or a replay would."""
        copy = Client()
        copy.cookies[settings.SESSION_COOKIE_NAME] = session_key
        return copy

    def assert_sent_to_sign_in(self, response):
        self.assertRedirects(response, reverse(settings.LOGIN_URL), fetch_redirect_response=False)

    def assert_sign_out_is_finished_by_the_next_page(self, client):
        """A session ended by a status request: the next page shows the automatic sign-out, once."""
        self.assertRedirects(client.get(self.page), self.expired, fetch_redirect_response=False)
        self.assertContains(client.get(self.expired), "You have been signed out")
        self.assert_sent_to_sign_in(client.get(self.page))


class SettingsTest(InactivityTestCase):
    def test_settings_reach_the_page_for_the_warning_script(self):
        """The script warns at remaining - warning seconds. When it does is shown by the browser tests."""
        self.sign_in()

        response = self.client.get(self.page)

        self.assertContains(response, 'data-remaining-seconds="900"')
        self.assertContains(response, 'data-warning-seconds="120"')

    @override_settings(USER_IDLE_TIMEOUT=600, USER_IDLE_WARNING=60)
    def test_settings_can_be_changed(self):
        self.sign_in()

        self.at(599)
        self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], 1)
        self.assertEqual(self.client.get(self.status).json()["warning_seconds"], 60)
        self.at(600)
        self.assertEqual(self.client.get(self.status).status_code, 401)


def load_settings(**variables):
    """Load the settings module in a fresh process with these environment variables."""
    env = os.environ.copy()
    env.pop("USER_IDLE_TIMEOUT_SECONDS", None)
    env.pop("USER_IDLE_WARNING_SECONDS", None)
    env.update({"DEBUG": "true", "SECRET_KEY": "test-secret-key", "SSO_MODE": "none"})  # pragma: allowlist secret
    env.update(variables)
    code = "import webcaf.settings as s; print(s.USER_IDLE_TIMEOUT, s.USER_IDLE_WARNING, s.ADMIN_IDLE_TIMEOUT)"
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False)


def test_settings_default_to_fifteen_minutes_with_a_two_minute_warning():
    result = load_settings()

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["900", "120", "5400"]


def test_settings_are_read_from_the_environment():
    result = load_settings(USER_IDLE_TIMEOUT_SECONDS="600", USER_IDLE_WARNING_SECONDS="60")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["600", "60", "5400"]


@pytest.mark.parametrize(("timeout", "warning"), [("120", "120"), ("120", "300"), ("900", "0")])
def test_settings_refuse_a_warning_that_is_not_shorter_than_the_timeout(timeout, warning):
    result = load_settings(USER_IDLE_TIMEOUT_SECONDS=timeout, USER_IDLE_WARNING_SECONDS=warning)

    assert result.returncode != 0
    assert "USER_IDLE_WARNING_SECONDS must be more than 0 and less than USER_IDLE_TIMEOUT_SECONDS" in result.stderr


class EnforcementTest(InactivityTestCase):
    def test_enforcement_allows_a_request_just_before_the_timeout(self):
        self.sign_in()

        self.at(TIMEOUT - 1)

        self.assertEqual(self.client.get(self.page).status_code, 200)

    def test_enforcement_refuses_a_request_at_the_timeout(self):
        self.sign_in()

        self.at(TIMEOUT)
        response = self.client.get(self.page)

        self.assertRedirects(response, self.expired, fetch_redirect_response=False)

    def test_enforcement_refuses_a_form_post_with_an_expired_session(self):
        self.sign_in()

        self.at(TIMEOUT + 1)
        response = self.client.post(self.page, {"anything": "x"})

        self.assertRedirects(response, self.expired, fetch_redirect_response=False)

    def test_enforcement_expired_session_cannot_be_renewed_or_reused_when_the_redirect_is_never_followed(self):
        """
        Asked for in the CS-844 review: the browser never loads /session-expired/, and the
        same cookie keeps being used, here to renew, to ask for the status and to save.
        """
        advisor = UserProfile.objects.get(role="cyber_advisor", organisation=self.test_organisation)
        self.sign_in(profile=advisor)
        key = self.client.session.session_key
        new_system = {
            "action": "confirm",
            "name": "Added with an expired session",
            "system_type": System.SYSTEM_TYPES[0][0],
            "last_assessed": System.ASSESSED_CHOICES[0][0],
            "system_owner": [System.OWNER_TYPES[0][0]],
            "hosting_type": [System.HOSTING_TYPES[0][0]],
            "corporate_services": [System.CORPORATE_SERVICES[0][0]],
        }

        self.at(TIMEOUT)
        # Renewal comes first, from a copied cookie: the expired session is told so, and is ended.
        response = self.copy_of(key).post(self.renew)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"active": False, "reason": "expired"})
        self.assertFalse(SessionStore().exists(key))

        # Nothing that follows brings it back, however often it is tried. For the first
        # minute the old cookie is told the session timed out, as another tab would be;
        # after that it is simply not signed in.
        for seconds, reason in ((TIMEOUT + 1, "expired"), (TIMEOUT + 59, "expired"), (TIMEOUT + 61, "signed-out")):
            self.at(seconds)
            with self.subTest(seconds=seconds):
                self.assertEqual(self.copy_of(key).post(self.renew).json(), {"active": False, "reason": reason})
                self.assertEqual(self.copy_of(key).get(self.status).json(), {"active": False, "reason": reason})
                page = self.copy_of(key).get(self.page)
                if reason == "expired":
                    self.assertRedirects(page, self.expired, fetch_redirect_response=False)
                else:
                    self.assert_sent_to_sign_in(page)
                saving = self.copy_of(key)
                self.assert_sent_to_sign_in(saving.post(reverse("create-new-system"), data=new_system))
                self.assertFalse(self.signed_in(saving))
        self.assertFalse(System.objects.filter(name="Added with an expired session").exists())
        self.assertFalse(SessionStore().exists(key))

    def test_enforcement_first_refused_page_ends_the_session_in_the_store(self):
        self.sign_in()
        key = self.client.session.session_key

        self.at(TIMEOUT)
        response = self.copy_of(key).get(self.page)  # refused; the redirect is never followed

        self.assertRedirects(response, self.expired, fetch_redirect_response=False)
        self.assertFalse(SessionStore().exists(key))
        self.at(TIMEOUT + 61)
        self.assert_sent_to_sign_in(self.copy_of(key).get(self.page))

    def test_enforcement_refused_session_stays_ended_if_the_timeout_is_raised_later(self):
        self.sign_in()
        key = self.client.session.session_key

        self.at(TIMEOUT)
        self.copy_of(key).get(self.page)
        self.at(TIMEOUT + 61)
        with override_settings(USER_IDLE_TIMEOUT=24 * 60 * 60):
            self.assert_sent_to_sign_in(self.copy_of(key).get(self.page))
            self.assertEqual(self.copy_of(key).post(self.renew).status_code, 401)

    def test_enforcement_starts_the_timeout_for_a_session_that_has_opened_no_page(self):
        client = Client()
        client.force_login(self.user_profile.user)

        self.assertEqual(client.get(self.status).json()["remaining_seconds"], TIMEOUT)
        self.at(TIMEOUT)

        self.assertEqual(client.get(self.status).json(), {"active": False, "reason": "expired"})
        self.assertFalse(self.signed_in(client))

    def test_enforcement_starts_the_timeout_at_sign_in(self):
        """No request after signing in: the first request 15 minutes later is refused."""
        for wait, refused in ((TIMEOUT - 1, False), (TIMEOUT, True)):
            with self.subTest(wait=wait):
                self.at(0)
                client = Client()
                client.force_login(self.user_profile.user)  # the sign-in itself, as the provider callback does
                key = client.session.session_key
                self.assertEqual(SessionStore(session_key=key)[LAST_ACTIVITY_SESSION_KEY], START)
                session = SessionStore(session_key=key)
                session["current_profile_id"] = self.user_profile.id
                session.save()  # not a request, so not activity

                self.at(wait)
                response = client.get(self.page)

                if refused:
                    self.assertRedirects(response, self.expired, fetch_redirect_response=False)
                    self.assertFalse(SessionStore().exists(key))
                else:
                    self.assertEqual(response.status_code, 200)


class ActivityTest(InactivityTestCase):
    def test_activity_on_a_page_restarts_the_full_timeout(self):
        self.sign_in()

        self.at(600)
        self.client.get(self.page)
        self.at(600 + TIMEOUT - 1)

        self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], 1)
        self.assertEqual(self.client.get(self.page).status_code, 200)

    def test_activity_is_not_recorded_by_asking_for_the_status(self):
        self.sign_in()

        for seconds in (300, 600, 899):
            self.at(seconds)
            self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], TIMEOUT - seconds)
        self.at(TIMEOUT)

        self.assertEqual(self.client.get(self.status).json(), {"active": False, "reason": "expired"})
        self.assert_sign_out_is_finished_by_the_next_page(self.client)

    def test_activity_is_not_recorded_by_a_get_of_the_renew_address(self):
        self.sign_in()

        self.at(600)
        response = self.client.get(self.renew)

        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], TIMEOUT - 600)

    def test_activity_is_not_recorded_by_requests_that_are_not_someone_using_webcaf(self):
        self.sign_in()

        self.at(600)
        requests = {
            "HEAD of a page": lambda: self.client.head(self.page),
            "OPTIONS of a page": lambda: self.client.options(self.page),
            "a missing page": lambda: self.client.get("/favicon.ico"),
            "the status address without its slash": lambda: self.client.get(self.status.rstrip("/")),
            "a browser prefetch": lambda: self.client.get(self.page, headers={"Sec-Purpose": "prefetch"}),
            "an older browser prefetch": lambda: self.client.get(self.page, headers={"Purpose": "prefetch"}),
        }
        for name, make_request in requests.items():
            with self.subTest(request=name):
                make_request()
                self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], TIMEOUT - 600)

    def test_activity_is_not_recorded_by_the_automatic_sign_out_page(self):
        self.sign_in()

        self.at(600)
        self.client.get(self.expired)

        self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], TIMEOUT - 600)


class RenewTest(InactivityTestCase):
    def test_renew_restarts_the_full_timeout(self):
        self.sign_in()

        self.at(TIMEOUT - 30)
        response = self.client.post(self.renew)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"active": True, "remaining_seconds": TIMEOUT, "warning_seconds": WARNING})
        self.at(TIMEOUT - 30 + TIMEOUT - 1)
        self.assertEqual(self.client.get(self.page).status_code, 200)

    def test_renew_is_refused_at_the_timeout(self):
        self.sign_in()

        self.at(TIMEOUT)
        response = self.client.post(self.renew)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"active": False, "reason": "expired"})
        self.assertFalse(self.signed_in())
        self.assertNotIn(LAST_ACTIVITY_SESSION_KEY, self.client.session)

    def test_renew_is_refused_without_a_session(self):
        response = self.client.post(self.renew)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"active": False, "reason": "signed-out"})

    def test_renew_is_not_undone_by_a_status_request_that_overlaps_it(self):
        """The status request loads the session, a renewal is saved, then the status request finishes."""
        from webcaf.webcaf.views import session_activity

        self.sign_in()
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        original = session_activity.session_state
        renewed = []

        def renew_meanwhile(request):
            if not renewed:
                renewed.append(True)
                self.at(730)
                self.assertEqual(self.copy_of(cookie).post(self.renew).json()["remaining_seconds"], TIMEOUT)
            return original(request)

        self.at(700)
        with patch.object(session_activity, "session_state", side_effect=renew_meanwhile):
            self.copy_of(cookie).get(self.status)

        self.assertEqual(SessionStore(session_key=cookie)[LAST_ACTIVITY_SESSION_KEY], START + 730)

    @override_settings(ENABLED_2FA=True)
    def test_renew_does_not_extend_a_session_waiting_for_its_2fa_code(self):
        self.client.force_login(self.user_profile.user)

        self.at(600)
        response = self.client.post(self.renew)

        self.assertEqual(response.json()["remaining_seconds"], TIMEOUT - 600)

    def test_renew_and_status_are_not_cached(self):
        self.sign_in()

        for response in (self.client.post(self.renew), self.client.get(self.status)):
            self.assertIn("no-store", response["Cache-Control"])


class AutomaticSignOutTest(InactivityTestCase):
    def test_sign_out_at_the_timeout_ends_the_session_and_shows_the_page(self):
        self.sign_in()

        self.at(TIMEOUT)
        response = self.client.get(self.page, follow=True)

        self.assertRedirects(response, self.expired)
        self.assertContains(response, "You have been signed out")
        self.assertFalse(self.signed_in())

    def test_sign_out_page_reached_from_the_status_answer_ends_the_session(self):
        self.sign_in()

        self.at(TIMEOUT)
        self.assertEqual(self.client.get(self.status).json()["reason"], "expired")
        response = self.client.get(self.expired)

        self.assertContains(response, "You have been signed out")
        self.assertFalse(self.signed_in())

    @override_settings(
        SSO_MODE="internal-access",
        OIDC_OP_LOGOUT_ENDPOINT="https://example.test/sign-out",
        OIDC_RP_CLIENT_ID="internal-access-client",
    )
    def test_sign_out_ended_by_a_status_request_is_finished_by_the_next_page(self):
        """A background request ends the session; whenever the person comes back, they see the sign-out."""
        self.sign_in()

        self.at(TIMEOUT)
        with patch("webcaf.webcaf.views.session_expired.provider_logout_url") as provider:
            self.assertEqual(self.client.get(self.status).json()["reason"], "expired")
        # The provider is not contacted by the status request: the page does that.
        provider.assert_not_called()
        self.assertIn(PENDING_SIGN_OUT_SESSION_KEY, self.client.session)
        self.assertEqual(self.client.get(self.status).json(), {"active": False, "reason": "expired"})

        pending = self.client.session[PENDING_SIGN_OUT_SESSION_KEY]

        self.at(TIMEOUT + 60 * 60)
        for page in ("/", self.page):
            with self.subTest(page=page):
                session = self.client.session
                session[PENDING_SIGN_OUT_SESSION_KEY] = pending
                session.save()
                self.assertRedirects(self.client.get(page), self.expired, fetch_redirect_response=False)
                response = self.client.get(self.expired)
                self.assertEqual(response.url, "https://example.test/sign-out?to_client=internal-access-client")
                self.assertNotIn(PENDING_SIGN_OUT_SESSION_KEY, self.client.session)

    def test_sign_out_leaves_nothing_to_reuse(self):
        self.sign_in()
        old_cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        self.at(TIMEOUT)
        self.client.get(self.page, follow=True)
        stale = Client()
        stale.cookies[settings.SESSION_COOKIE_NAME] = old_cookie

        self.assertEqual(stale.post(self.renew).status_code, 401)
        self.assertFalse(self.signed_in(stale))
        self.at(TIMEOUT + 61)
        self.assert_sent_to_sign_in(self.copy_of(old_cookie).get(self.page))


class NoJavascriptTest(InactivityTestCase):
    def test_no_javascript_page_reloads_itself_just_after_the_timeout(self):
        self.sign_in()

        response = self.client.get(self.page)

        self.assertContains(
            response,
            f'<noscript><meta http-equiv="Refresh" content="{TIMEOUT + 2}; url={self.page}?idle-check=1"/></noscript>',
            html=False,
        )

    def test_no_javascript_reload_keeps_the_page_address_and_is_not_activity(self):
        self.sign_in()

        self.at(600)
        response = self.client.get(self.page, {"tab": "systems", "idle-check": "1"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'content="{TIMEOUT - 600 + 2}; url={self.page}?tab=systems&amp;idle-check=1"')
        self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], TIMEOUT - 600)

    def test_no_javascript_tabs_left_open_do_not_keep_the_session_alive(self):
        """Two tabs reload themselves when the session would expire; neither reload renews it."""
        self.sign_in()
        self.at(600)
        self.client.get(self.page)  # the second tab is opened, which is activity

        reload = {"idle-check": "1"}
        self.at(902)  # the first tab reloads
        self.assertEqual(self.client.get(self.page, reload).status_code, 200)
        self.at(600 + TIMEOUT + 2)  # the second tab reloads
        self.assertRedirects(self.client.get(self.page, reload), self.expired, fetch_redirect_response=False)
        self.assertFalse(self.signed_in())

    def test_no_javascript_reload_after_the_timeout_signs_the_person_out(self):
        self.sign_in()

        self.at(TIMEOUT + 2)
        response = self.client.get(self.page, follow=True)

        self.assertContains(response, "You have been signed out")
        self.assertFalse(self.signed_in())

    def test_no_javascript_return_after_a_long_sleep_is_refused(self):
        self.sign_in()

        self.at(8 * 60 * 60)

        self.assertRedirects(self.client.get(self.page), self.expired, fetch_redirect_response=False)
        self.assertEqual(self.client.post(self.renew).status_code, 401)

    def test_no_javascript_signed_out_pages_do_not_reload_or_warn(self):
        response = self.client.get(reverse("signed-out"))

        self.assertNotContains(response, 'http-equiv="Refresh"')
        self.assertNotContains(response, "session-timeout-warning")


class SavedWorkTest(InactivityTestCase):
    def test_saved_work_is_unchanged_by_expiry(self):
        self.sign_in()
        system = System.objects.filter(organisation=self.test_organisation).first()
        Assessment.objects.create(
            system=system, status="draft", assessment_period="25/26", assessments_data={"saved": "answer"}
        )

        def saved_work():
            return [list(model.objects.order_by("pk").values()) for model in (Assessment, System, UserProfile)]

        before = saved_work()

        self.at(TIMEOUT)
        self.client.get(self.page, follow=True)

        self.assertFalse(self.signed_in())
        self.assertEqual(saved_work(), before)


class WarningMarkupTest(InactivityTestCase):
    def test_warning_announces_the_countdown_to_screen_readers(self):
        self.sign_in()

        response = self.client.get(self.page)

        self.assertContains(
            response,
            '<p class="govuk-visually-hidden" role="status" aria-live="polite" data-countdown-announcement></p>',
            html=True,
        )
        self.assertContains(response, 'aria-labelledby="session-timeout-warning-heading"')

    def test_warning_shows_no_template_comments(self):
        self.sign_in()

        content = self.client.get(self.page).content.decode()

        self.assertNotIn("{#", content)
        self.assertNotIn("#}", content)
        self.assertNotIn("data-sign-out, so the script", content)

    def test_every_sign_out_form_is_marked_so_it_is_not_activity(self):
        self.sign_in()

        content = self.client.get(self.page).content.decode()
        forms = re.findall(rf'<form[^>]*action="{reverse("logout")}"[^>]*>', content)

        self.assertGreaterEqual(len(forms), 2)  # the header and the warning
        for form in forms:
            self.assertIn("data-sign-out", form)

    def test_sign_out_pages_tell_other_tabs(self):
        for page in (reverse("signed-out"), self.expired):
            with self.subTest(page=page):
                self.assertContains(self.client.get(page), "webcaf/js/session-ended.js")


class UserScopeTest(InactivityTestCase):
    def test_user_scope_covers_every_main_service_role(self):
        for user_name in ("organisation_user", "organisation_lead", "cyber_advisor", "assessor"):
            with self.subTest(role=user_name):
                self.at(0)
                client = Client()
                client.force_login(self.org_map["Big organisation"]["users"][user_name])
                client.get(self.status)
                client.post(self.renew)

                self.at(TIMEOUT - 1)
                self.assertEqual(client.get(self.status).json()["remaining_seconds"], 1)
                self.at(TIMEOUT)
                self.assertEqual(client.get(self.status).json(), {"active": False, "reason": "expired"})
                self.assert_sign_out_is_finished_by_the_next_page(client)

    def test_user_scope_leaves_django_admin_staff_on_their_own_timeout(self):
        staff = User.objects.create_superuser("staff", "staff@example.gov.uk", "x")
        self.client.force_login(staff)
        admin = reverse("admin:index")
        self.assertEqual(self.client.get(admin).status_code, 200)

        self.at(TIMEOUT + 60)
        response = self.client.get(admin)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "session-timeout-warning")
        self.at(TIMEOUT + 60 + 90 * 60)
        self.assertRedirects(self.client.get(admin), self.expired, fetch_redirect_response=False)

    def test_user_scope_tells_a_django_admin_session_it_has_no_main_service_session(self):
        User.objects.create_superuser("staff", "staff@example.gov.uk", "x")
        self.client.post(reverse("admin:login"), {"username": "staff", "password": "x"})  # pragma: allowlist secret
        self.assertTrue(self.signed_in())
        self.client.get(reverse("admin:index"))

        self.at(600)
        for response in (self.client.get(self.status), self.client.post(self.renew)):
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json(), {"active": False, "reason": "signed-out"})

        self.assertTrue(self.signed_in())
        self.assertEqual(self.client.session[LAST_ACTIVITY_SESSION_KEY], START)


class SecurityTest(InactivityTestCase):
    def test_security_renew_needs_a_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        self.sign_in(client)

        self.at(600)
        response = client.post(self.renew)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(client.get(self.status).json()["remaining_seconds"], TIMEOUT - 600)

    def test_security_renew_works_with_the_token_from_the_page(self):
        client = Client(enforce_csrf_checks=True)
        self.sign_in(client)
        token = re.search(r'data-csrf-token="([^"]+)"', client.get(self.page).content.decode()).group(1)

        self.at(600)
        response = client.post(self.renew, headers={"X-CSRFToken": token})

        self.assertEqual(response.json()["remaining_seconds"], TIMEOUT)

    def test_security_renew_does_not_extend_another_persons_session(self):
        other_profile = self.org_map["Big organisation"]["users"]["organisation_lead"]
        other = Client()
        other.force_login(other_profile)
        other.get(self.status)
        other.post(self.renew)
        self.sign_in()

        self.at(TIMEOUT - 1)
        self.client.post(self.renew)
        self.at(TIMEOUT)

        self.assertEqual(self.client.get(self.status).status_code, 200)
        self.assertEqual(other.get(self.status).json(), {"active": False, "reason": "expired"})

    def test_security_status_says_nothing_about_the_person(self):
        self.sign_in()

        self.assertEqual(set(self.client.get(self.status).json()), {"active", "remaining_seconds", "warning_seconds"})

    def test_security_session_signed_out_cannot_be_renewed_from_a_stale_tab(self):
        self.sign_in()
        stale = Client()
        stale.cookies[settings.SESSION_COOKIE_NAME] = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        with patch("webcaf.webcaf.views.general.provider_logout_url", return_value=None):
            self.client.post(reverse("logout"))
        response = stale.post(self.renew)

        self.assertEqual(response.json(), {"active": False, "reason": "signed-out"})
        self.assertFalse(self.signed_in(stale))
        self.assertRedirects(stale.get(self.page), reverse(settings.LOGIN_URL), fetch_redirect_response=False)

    def test_security_session_ended_between_the_renewals_check_and_write_stays_ended(self):
        """
        The sign-out lands at the last moment: after the renewal has decided to save, just
        before the write reaches the store. The deleted session must not be written back.
        """
        import redis

        self.sign_in()
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        original_set = redis.Redis.set
        signed_out = []

        def sign_out_just_before_the_write(client, name, value, *args, **kwargs):
            key = name.decode() if isinstance(name, bytes) else str(name)
            if not signed_out and cookie in key:
                signed_out.append(True)
                with patch("webcaf.webcaf.views.general.provider_logout_url", return_value=None):
                    self.client.post(reverse("logout"))
            return original_set(client, name, value, *args, **kwargs)

        racing = Client(raise_request_exception=False)
        racing.cookies[settings.SESSION_COOKIE_NAME] = cookie
        self.at(600)
        with patch.object(redis.Redis, "set", autospec=True, side_effect=sign_out_just_before_the_write):
            response = racing.post(self.renew)

        self.assertTrue(signed_out)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(SessionStore().exists(cookie))
        after = Client()
        after.cookies[settings.SESSION_COOKIE_NAME] = cookie
        self.assertEqual(after.get(self.status).json(), {"active": False, "reason": "signed-out"})
        self.assert_sent_to_sign_in(after.get(self.page))

    def test_security_session_ended_by_the_timeout_during_a_page_request_stays_ended(self):
        """Another instance ends the timed-out session while a page request is still running."""
        self.sign_in()
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        def other_instance_ends_it(*args, **kwargs):
            SessionStore(session_key=cookie).delete()
            from django.http import HttpResponse

            return HttpResponse("ok")

        self.at(600)
        racing = Client(raise_request_exception=False)
        racing.cookies[settings.SESSION_COOKIE_NAME] = cookie
        with patch("webcaf.webcaf.views.general.Index.get", side_effect=other_instance_ends_it):
            racing.get("/")

        self.assertFalse(SessionStore().exists(cookie))

    def test_security_session_ended_while_a_renewal_is_in_flight_stays_ended(self):
        self.sign_in()
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        def sign_out_first(request):
            # The sign-out lands after the renewal has loaded the session and before it saves.
            with patch("webcaf.webcaf.views.general.provider_logout_url", return_value=None):
                self.client.post(reverse("logout"))
            from webcaf.session import record_activity

            record_activity(request)

        racing = Client(raise_request_exception=False)
        racing.cookies[settings.SESSION_COOKIE_NAME] = cookie
        with patch("webcaf.webcaf.views.session_activity.record_activity", side_effect=sign_out_first):
            response = racing.post(self.renew)

        self.assertEqual(response.status_code, 400)
        after = Client()
        after.cookies[settings.SESSION_COOKIE_NAME] = cookie
        self.assertEqual(after.get(self.status).json(), {"active": False, "reason": "signed-out"})

    def test_security_page_request_that_finishes_after_a_renewal_does_not_move_the_deadline_back(self):
        """A slow page request loads the session, a renewal is saved, then the page request saves."""
        from django.http import HttpResponse

        self.sign_in()
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        def renewed_meanwhile(*args, **kwargs):
            self.at(730)
            self.assertEqual(self.copy_of(cookie).post(self.renew).json()["remaining_seconds"], TIMEOUT)
            return HttpResponse("ok")

        self.at(700)
        with patch("webcaf.webcaf.views.general.Index.get", side_effect=renewed_meanwhile):
            self.assertEqual(self.copy_of(cookie).get("/").status_code, 200)

        self.assertEqual(SessionStore(session_key=cookie)[LAST_ACTIVITY_SESSION_KEY], START + 730)
        self.assertEqual(self.copy_of(cookie).get(self.status).json()["remaining_seconds"], TIMEOUT)

    def test_security_timeout_decided_on_an_old_copy_does_not_end_a_session_renewed_meanwhile(self):
        """
        A request loads the session and finds it timed out. Before it can end the session,
        another instance saves a renewal. The renewed session must not be ended.
        """
        requests = {
            "a page": lambda client: client.get(self.page),
            "a status request": lambda client: client.get(self.status),
            "a renewal": lambda client: client.post(self.renew),
            "the automatic sign-out page": lambda client: client.get(self.expired),
        }
        original = SessionStore.delete_if_idle_since
        for name, send in requests.items():
            with self.subTest(request=name):
                self.at(0)
                client = self.sign_in(Client())
                cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
                renewed = []

                def renewed_on_another_instance(store, cutoff):
                    if not renewed:
                        renewed.append(True)
                        other = SessionStore(session_key=cookie)
                        other[LAST_ACTIVITY_SESSION_KEY] = START + TIMEOUT - 1
                        other.save()
                    return original(store, cutoff)

                self.at(TIMEOUT)
                with patch.object(
                    SessionStore, "delete_if_idle_since", autospec=True, side_effect=renewed_on_another_instance
                ):
                    response = send(client)

                self.assertTrue(renewed)
                self.assertNotEqual(response.status_code, 401)
                self.assertTrue(SessionStore().exists(cookie))
                self.assertTrue(self.signed_in(client))
                self.assertGreaterEqual(
                    SessionStore(session_key=cookie)[LAST_ACTIVITY_SESSION_KEY], START + TIMEOUT - 1
                )
                self.assertEqual(client.get(self.page).status_code, 200)


@override_settings(SSO_MODE="one-login")
class ProviderTokenRetentionTest(InactivityTestCase):
    """After an automatic sign-out only the ID token is kept, apart from any session, for a limited time."""

    TOKEN = {"access_token": "access-secret", "refresh_token": "refresh-secret", "id_token": "the-id-token"}

    def expire_with_token(self):
        from govuk_onelogin_django.utils import TOKEN_SESSION_KEY

        self.sign_in()
        session = self.client.session
        session[TOKEN_SESSION_KEY] = dict(self.TOKEN)
        session.save()
        self.at(TIMEOUT)
        self.assertEqual(self.client.get(self.status).json()["reason"], "expired")
        return self.client.session[PENDING_SIGN_OUT_SESSION_KEY]

    def kept(self, pending):
        from django.core.cache import caches

        from webcaf.webcaf.views.session_expired import PROVIDER_SIGN_OUT_CACHE_KEY

        cache = caches[settings.SESSION_CACHE_ALIAS]
        key = PROVIDER_SIGN_OUT_CACHE_KEY.format(handle=pending["provider_sign_out"])
        self.addCleanup(cache.delete, key)
        return cache, key

    def logout_url(self, request, post_logout_redirect_uri=None):
        from govuk_onelogin_django.utils import TOKEN_SESSION_KEY

        return "https://provider.test/logout?id_token_hint=" + request.session[TOKEN_SESSION_KEY]["id_token"]

    def test_token_retention_keeps_only_the_id_token_and_none_of_it_in_the_session(self):
        from govuk_onelogin_django.utils import TOKEN_SESSION_KEY

        pending = self.expire_with_token()
        cache, key = self.kept(pending)

        self.assertEqual(cache.get(key), {TOKEN_SESSION_KEY: {"id_token": "the-id-token"}})
        replacement = repr(dict(self.client.session.items()))
        for secret in self.TOKEN.values():
            self.assertNotIn(secret, replacement)
        self.assertEqual(set(pending), {"at", "provider_sign_out", "staff"})

    def test_token_retention_is_limited_to_the_retention_period(self):
        from webcaf.webcaf.views.session_expired import PROVIDER_SIGN_OUT_RETENTION

        cache, key = self.kept(self.expire_with_token())
        stored_key = cache.make_and_validate_key(key)

        seconds_to_live = cache._cache.get_client(stored_key).ttl(stored_key)

        self.assertEqual(PROVIDER_SIGN_OUT_RETENTION, 60 * 60)
        self.assertGreater(seconds_to_live, PROVIDER_SIGN_OUT_RETENTION - 60)
        self.assertLessEqual(seconds_to_live, PROVIDER_SIGN_OUT_RETENTION)

    def test_token_retention_id_token_is_used_once_to_end_the_provider_session(self):
        from govuk_onelogin_django.utils import TOKEN_SESSION_KEY

        cache, key = self.kept(self.expire_with_token())

        with patch("webcaf.webcaf.views.general.get_one_login_logout_url", side_effect=self.logout_url):
            response = self.client.get(self.expired)

        self.assertEqual(response.url, "https://provider.test/logout?id_token_hint=the-id-token")
        self.assertIsNone(cache.get(key))
        self.assertNotIn(TOKEN_SESSION_KEY, self.client.session)

    def test_token_retention_after_the_period_the_page_is_shown_without_the_provider(self):
        cache, key = self.kept(self.expire_with_token())
        cache.delete(key)  # what the store does itself when the retention period ends

        with patch("webcaf.webcaf.views.general.get_one_login_logout_url") as provider:
            response = self.client.get(self.expired)

        provider.assert_not_called()
        self.assertContains(response, "You have been signed out")

    def test_token_retention_ends_when_the_person_signs_in_again_first(self):
        cache, key = self.kept(self.expire_with_token())
        self.assertIsNotNone(cache.get(key))

        self.client.force_login(self.user_profile.user)

        self.assertIsNone(cache.get(key))

    @override_settings(SSO_MODE="internal-access")
    def test_token_retention_keeps_nothing_for_internal_access(self):
        pending = self.expire_with_token()

        self.assertIsNone(pending["provider_sign_out"])


class NotActivityTest(InactivityTestCase):
    """Requests that are refused, or that nobody made on purpose, do not restart the timeout."""

    def remaining(self):
        return (
            self.copy_of(self.client.cookies[settings.SESSION_COOKIE_NAME].value)
            .get(self.status)
            .json()["remaining_seconds"]
        )

    def test_not_activity_a_post_refused_for_its_missing_csrf_token(self):
        self.sign_in()
        strict = Client(enforce_csrf_checks=True)
        strict.cookies[settings.SESSION_COOKIE_NAME] = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        self.at(600)
        self.assertEqual(strict.post(self.page).status_code, 403)

        self.assertEqual(self.remaining(), TIMEOUT - 600)

    def test_not_activity_a_request_with_a_method_the_page_does_not_allow(self):
        self.sign_in()

        self.at(600)
        self.assertEqual(self.client.put(self.renew).status_code, 405)
        self.assertEqual(self.client.delete(reverse("logout")).status_code, 405)

        self.assertEqual(self.remaining(), TIMEOUT - 600)

    def test_not_activity_page_not_found_shows_the_true_time_left(self):
        """The page is made after the activity time is put back, so the script is not told 15 minutes."""
        self.sign_in()

        self.at(600)
        response = self.client.get("/no-such-page/")

        self.assertEqual(response.status_code, 404)
        self.assertContains(response, f'data-remaining-seconds="{TIMEOUT - 600}"', status_code=404)
        self.assertEqual(self.remaining(), TIMEOUT - 600)

    def test_activity_is_recorded_by_a_form_posted_from_a_page_reloaded_without_javascript(self):
        """The reload marker stays in the address of a form with no action. Submitting it is activity."""
        advisor = UserProfile.objects.get(role="cyber_advisor", organisation=self.test_organisation)
        self.sign_in(profile=advisor)

        self.at(600)
        response = self.client.post(reverse("create-new-system") + "?idle-check=1", data={"action": "change"})

        self.assertLess(response.status_code, 400)
        self.assertEqual(self.remaining(), TIMEOUT)

    def test_browser_cannot_set_the_activity_time_or_the_time_left(self):
        self.sign_in()
        forged = {"last_activity": START + 10_000_000, "remaining_seconds": 99_999, "active": "true"}

        self.at(600)
        self.assertEqual(self.client.get(self.status, data=forged).json()["remaining_seconds"], TIMEOUT - 600)
        self.assertEqual(self.client.post(self.renew, data=forged).json()["remaining_seconds"], TIMEOUT)

        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertEqual(SessionStore(session_key=key)[LAST_ACTIVITY_SESSION_KEY], START + 600)

    def test_status_request_does_not_save_the_session_it_only_read(self):
        self.sign_in()

        self.at(600)
        with patch.object(SessionStore, "save", autospec=True) as save:
            self.assertEqual(self.client.get(self.status).json()["remaining_seconds"], TIMEOUT - 600)

        save.assert_not_called()


class PageSettingsTest(InactivityTestCase):
    @override_settings(USER_IDLE_TIMEOUT=600, USER_IDLE_WARNING=300)
    def test_settings_changed_reach_the_page_for_the_warning_script(self):
        self.sign_in()

        response = self.client.get(self.page)

        self.assertContains(response, 'data-remaining-seconds="600"')
        self.assertContains(response, 'data-warning-seconds="300"')

    def test_pdf_of_a_page_has_no_warning_and_no_reload(self):
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        request = RequestFactory().get(self.page)
        request.user = self.user_profile.user
        request.session = SessionStore()
        request.csp_nonce = "nonce"

        on_screen = render_to_string("help.html", {}, request=request)
        as_pdf = render_to_string("help.html", {"pdf_printing": True}, request=request)

        self.assertIn("session-timeout-warning", on_screen)
        self.assertIn('http-equiv="Refresh"', on_screen)
        for text in (
            "session-timeout-warning",
            "You are about to be signed out",
            "Stay signed in",
            'http-equiv="Refresh"',
        ):
            self.assertNotIn(text, as_pdf)

    def test_no_javascript_reload_address_cannot_leave_webcaf(self):
        self.sign_in()

        for path in ("//evil.example/x", "//evil.example/", "/\\evil.example/"):
            with self.subTest(path=path):
                content = self.client.get("/", PATH_INFO=path).content.decode()

                refresh = re.search(r'http-equiv="Refresh" content="\d+; url=([^"]*)"', content).group(1)
                self.assertTrue(refresh.startswith("/"))
                self.assertFalse(refresh.startswith("//"))
                self.assertNotIn("\\", refresh)

    def test_no_javascript_reload_address_keeps_the_page_address(self):
        from django.test import RequestFactory

        from webcaf.context_processors import reload_path

        self.assertEqual(reload_path(RequestFactory().get("/my-account/")), "/my-account/")
        self.assertEqual(reload_path(RequestFactory().get("/a%3Fb/")), "/a%3Fb/")


def test_settings_left_empty_use_the_defaults():
    result = load_settings(USER_IDLE_TIMEOUT_SECONDS="", USER_IDLE_WARNING_SECONDS=" ")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["900", "120", "5400"]


@pytest.mark.parametrize("value", ["15m", "900.0", "fifteen"])
def test_settings_refuse_a_value_that_is_not_whole_seconds(value):
    result = load_settings(USER_IDLE_TIMEOUT_SECONDS=value)

    assert result.returncode != 0
    assert "USER_IDLE_TIMEOUT_SECONDS must be a whole number of seconds" in result.stderr


class EndedSessionTest(InactivityTestCase):
    """What other requests, tabs and background fetches see once the timeout has ended a session."""

    def test_ended_session_second_request_with_the_old_cookie_keeps_the_sign_out(self):
        """
        Two tabs ask at the same moment with the same cookie. The first ends the session.
        The second must not look like someone who never signed in: its answer would delete
        the replacement cookie, and the provider session would never be ended.
        """
        self.sign_in()
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        self.at(TIMEOUT)
        first, second = self.copy_of(key), self.copy_of(key)
        self.assertEqual(first.get(self.status).json(), {"active": False, "reason": "expired"})
        response = second.get(self.page)

        self.assertRedirects(response, self.expired, fetch_redirect_response=False)
        cookie = response.cookies.get(settings.SESSION_COOKIE_NAME)
        self.assertTrue(cookie is None or cookie.value)  # not deleted
        self.assertIn(PENDING_SIGN_OUT_SESSION_KEY, second.session)
        # Whichever cookie the browser keeps, the page still ends the provider session.
        with (
            override_settings(SSO_MODE="internal-access"),
            patch(
                "webcaf.webcaf.views.session_expired.provider_logout_url", return_value="https://provider.test/sign-out"
            ),
        ):
            self.assertEqual(second.get(self.expired).url, "https://provider.test/sign-out")
        self.assertFalse(self.signed_in(second))

    def test_ended_session_sign_out_page_is_not_used_up_by_requests_nobody_sees(self):
        self.sign_in()

        self.at(TIMEOUT)
        self.assertEqual(self.client.get(self.status).json()["reason"], "expired")
        background = {
            "a missing icon": lambda: self.client.get("/favicon.ico"),
            "a prefetch": lambda: self.client.get(self.page, headers={"Sec-Purpose": "prefetch"}),
            "an image request": lambda: self.client.get(self.page, headers={"Sec-Fetch-Dest": "image"}),
            "a HEAD of the sign-out page": lambda: self.client.head(self.expired),
        }
        for name, send in background.items():
            with self.subTest(request=name):
                response = send()

                self.assertNotEqual(getattr(response, "url", None), self.expired)
                self.assertFalse(str(getattr(response, "url", "")).startswith("https://"))
                self.assertIn(PENDING_SIGN_OUT_SESSION_KEY, self.client.session)

        # The page the person opens next still shows the automatic sign-out.
        self.assert_sign_out_is_finished_by_the_next_page(self.client)

    def test_ended_session_is_logged_with_its_user_whichever_request_ended_it(self):
        requests = {
            "a page": lambda client: client.get(self.page),
            "a status request": lambda client: client.get(self.status),
            "a renewal": lambda client: client.post(self.renew),
            "the automatic sign-out page": lambda client: client.get(self.expired),
        }
        for name, send in requests.items():
            with self.subTest(request=name):
                self.at(0)
                client = self.sign_in(Client())

                self.at(TIMEOUT)
                with self.assertLogs("webcaf.webcaf.views.session_expired", level="INFO") as logs:
                    send(client)

                self.assertIn(f"User {self.user_profile.user.pk} timed out", "\n".join(logs.output))

    def test_ended_session_store_outage_is_an_error_not_a_sign_out(self):
        """A store that cannot be reached must not tell the script, or the browser, the person signed out."""
        import redis

        self.sign_in()
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        requests = {
            "a status request": lambda client: client.get(self.status),
            "a renewal": lambda client: client.post(self.renew),
            "a page": lambda client: client.get(self.page),
        }

        self.at(600)
        for name, send in requests.items():
            with self.subTest(request=name):
                client = Client(raise_request_exception=False)
                client.cookies[settings.SESSION_COOKIE_NAME] = key
                with patch.object(redis.Redis, "get", side_effect=redis.exceptions.ConnectionError("down")):
                    response = send(client)

                self.assertEqual(response.status_code, 500)
                self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

        # When the store answers again the session is still there.
        self.assertTrue(self.copy_of(key).get(self.status).json()["active"])
