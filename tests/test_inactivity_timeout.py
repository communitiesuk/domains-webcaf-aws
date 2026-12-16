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
from django.contrib.sessions.backends.cache import SessionStore
from django.test import Client, override_settings
from django.urls import reverse

from tests.test_views.base_view_test import BaseViewTest
from webcaf.session import LAST_ACTIVITY_SESSION_KEY
from webcaf.webcaf.models import System, UserProfile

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


class SettingsTest(InactivityTestCase):
    def test_settings_reach_the_page_so_the_warning_shows_after_thirteen_minutes(self):
        self.sign_in()

        response = self.client.get(self.page)

        self.assertContains(response, 'data-remaining-seconds="900"')
        self.assertContains(response, 'data-warning-seconds="120"')
        self.assertEqual(response.context["SESSION_TIMEOUT"]["remaining_seconds"] - WARNING, 13 * 60)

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

        # Nothing that follows brings it back, however often it is tried.
        for seconds in (TIMEOUT + 1, TIMEOUT + 60, TIMEOUT + 3600):
            self.at(seconds)
            for client in (self.client, self.copy_of(key)):
                with self.subTest(seconds=seconds, client="original" if client is self.client else "copy"):
                    self.assertEqual(client.post(self.renew).json(), {"active": False, "reason": "signed-out"})
                    self.assertEqual(client.get(self.status).json(), {"active": False, "reason": "signed-out"})
                    self.assert_sent_to_sign_in(client.get(self.page))
                    self.assert_sent_to_sign_in(client.post(reverse("create-new-system"), data=new_system))
                    self.assertFalse(self.signed_in(client))
        self.assertFalse(System.objects.filter(name="Added with an expired session").exists())
        self.assertFalse(SessionStore().exists(key))

    def test_enforcement_first_refused_page_ends_the_session_in_the_store(self):
        self.sign_in()
        key = self.client.session.session_key

        self.at(TIMEOUT)
        response = self.copy_of(key).get(self.page)  # refused; the redirect is never followed

        self.assertRedirects(response, self.expired, fetch_redirect_response=False)
        self.assertFalse(SessionStore().exists(key))
        self.assert_sent_to_sign_in(self.copy_of(key).get(self.page))

    def test_enforcement_refused_session_stays_ended_if_the_timeout_is_raised_later(self):
        self.sign_in()
        key = self.client.session.session_key

        self.at(TIMEOUT)
        self.copy_of(key).get(self.page)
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
        self.assert_sent_to_sign_in(self.client.get(self.page))

    def test_activity_is_not_recorded_by_a_get_of_the_renew_address(self):
        self.sign_in()

        self.at(600)
        response = self.client.get(self.renew)

        self.assertEqual(response.status_code, 405)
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

    def test_sign_out_leaves_nothing_to_reuse(self):
        self.sign_in()
        old_cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value

        self.at(TIMEOUT)
        self.client.get(self.page, follow=True)
        stale = Client()
        stale.cookies[settings.SESSION_COOKIE_NAME] = old_cookie

        self.assertEqual(stale.post(self.renew).status_code, 401)
        self.assertRedirects(stale.get(self.page), reverse(settings.LOGIN_URL), fetch_redirect_response=False)


class NoJavascriptTest(InactivityTestCase):
    def test_no_javascript_page_reloads_itself_just_after_the_timeout(self):
        self.sign_in()

        response = self.client.get(self.page)

        self.assertContains(
            response, f'<noscript><meta http-equiv="Refresh" content="{TIMEOUT + 2}"/></noscript>', html=False
        )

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
        before = list(System.objects.order_by("pk").values())

        self.at(TIMEOUT)
        self.client.get(self.page, follow=True)

        self.assertFalse(self.signed_in())
        self.assertEqual(list(System.objects.order_by("pk").values()), before)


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
                self.assert_sent_to_sign_in(client.get(self.page))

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
