import re
from datetime import datetime, timezone
from unittest.mock import patch

from django.conf import settings
from django.http import HttpResponse
from django.test import Client, SimpleTestCase, override_settings


@override_settings(DEBUG=False, MAINTENANCE_MODE=False, WHITENOISE_USE_FINDERS=True)
class ServiceAvailabilityTests(SimpleTestCase):
    @override_settings(
        MAINTENANCE_MODE=True,
        MAINTENANCE_MESSAGE="Upgrading <WebCAF>.",
        MAINTENANCE_RETURN_AT=datetime(2027, 7, 1, 11, 30, tzinfo=timezone.utc),
    )
    def test_planned_outage_bypasses_sessions_and_blocks_writes(self):
        client = Client(enforce_csrf_checks=True)
        client.cookies[settings.SESSION_COOKIE_NAME] = "existing-session"
        with (
            patch.dict("os.environ", {"ENVIRONMENT": "prod"}),
            patch("django.contrib.sessions.backends.cache.SessionStore.load", side_effect=AssertionError),
            patch("webcaf.webcaf.views.general.Index.dispatch", side_effect=AssertionError) as dispatch,
        ):
            for response in (client.get("/"), client.post("/my-account/", {"draft": "data"})):
                self.assertContains(response, "Sorry, the service is unavailable", status_code=503)
                self.assertContains(response, "Upgrading &lt;WebCAF&gt;.", status_code=503)
                self.assertContains(response, "12:30pm on Thursday 1 July<br>2027", status_code=503)
                self.assertContains(response, "If you need help before then, email", status_code=503)
                self.assertContains(response, "email caf@localdigital.gov.uk.", status_code=503)
                self.assertNotContains(response, "mailto:", status_code=503)
                self.assertContains(
                    response,
                    "Anything you have already saved has been kept. You do not need to start\u00a0again.",
                    status_code=503,
                )
                self.assertContains(response, "This is a new service.", status_code=503)
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assert_script_nonce(response)
            dispatch.assert_not_called()
            self.assertEqual(client.get("/assets/application.css").status_code, 200)

    def test_health_check_is_independent_of_maintenance_and_sessions(self):
        self.client.cookies[settings.SESSION_COOKIE_NAME] = "existing-session"
        with patch("django.contrib.sessions.backends.cache.SessionStore.load", side_effect=AssertionError):
            for enabled in (False, True):
                with (
                    self.subTest(enabled=enabled),
                    self.settings(
                        MAINTENANCE_MODE=enabled,
                        MAINTENANCE_MESSAGE="Maintenance",
                        MAINTENANCE_RETURN_AT=datetime(2027, 1, 1, tzinfo=timezone.utc),
                    ),
                ):
                    self.assertContains(self.client.get("/health/"), "OK")
                    self.assertEqual(self.client.head("/health/").status_code, 200)
                    self.assertEqual(self.client.post("/health/").status_code, 405)
                    if enabled:
                        self.assertEqual(self.client.get("/health").status_code, 503)

    def test_normal_landing_page_has_script_nonce_with_analytics_disabled(self):
        with patch.dict("os.environ", {"GOOGLE_ANALYTICS_ID": ""}):
            response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assert_script_nonce(response)

    @override_settings(
        MAINTENANCE_MODE=True,
        MAINTENANCE_MESSAGE="",
        MAINTENANCE_RETURN_AT=datetime(2027, 7, 1, 8, tzinfo=timezone.utc),
    )
    def test_planned_outage_can_show_only_the_figma_copy(self):
        response = self.client.get("/")
        self.assertContains(response, "9am on Thursday 1 July<br>2027", status_code=503)
        self.assertNotContains(response, '<p class="govuk-body"></p>', status_code=503, html=True)

    def test_unhandled_error_uses_generic_500_page(self):
        client = Client(raise_request_exception=False)
        with patch("webcaf.webcaf.views.general.Index.dispatch", side_effect=RuntimeError("private details")):
            response = client.get("/")

        self.assertContains(response, "Sorry, the service is unavailable", status_code=500)
        self.assertContains(response, "We are fixing a problem with the service. Try again later.", status_code=500)
        self.assertContains(
            response,
            "Anything you have already saved has been kept. You do not need to<br>start\u00a0again.",
            status_code=500,
        )
        self.assertContains(response, "If you need help, email", status_code=500)
        self.assertContains(response, "email caf@localdigital.gov.uk.", status_code=500)
        self.assertNotContains(response, "mailto:", status_code=500)
        self.assertNotContains(response, "<time", status_code=500)
        self.assertNotContains(response, "private details", status_code=500)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assert_script_nonce(response)

    def test_explicit_error_responses_use_generic_page(self):
        for status in (500, 503):
            with self.subTest(status=status):
                headers = {"Retry-After": "60"} if status == 503 else {}
                unavailable = HttpResponse("private details", status=status, headers=headers)
                with patch("webcaf.webcaf.views.general.Index.dispatch", return_value=unavailable):
                    response = self.client.get("/")

                self.assertContains(response, "Sorry, the service is unavailable", status_code=status)
                self.assertContains(
                    response, "We are fixing a problem with the service. Try again later.", status_code=status
                )
                self.assertNotContains(response, "private details", status_code=status)
                self.assertEqual(response.headers.get("Retry-After"), headers.get("Retry-After"))
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assert_script_nonce(response)

    def test_configured_unplanned_copy_is_rendered_as_plain_text(self):
        copy = {**settings.OUTAGE_COPY, "unplanned_message": "Try again <later>.", "contact_email": "help@example.org"}
        with (
            self.settings(OUTAGE_COPY=copy),
            patch("webcaf.webcaf.views.general.Index.dispatch", return_value=HttpResponse(status=503)),
        ):
            response = self.client.get("/")

        self.assertContains(response, "Try again &lt;later&gt;.", status_code=503)
        self.assertContains(response, "email help@example.org.", status_code=503)
        self.assertNotContains(response, "mailto:", status_code=503)

    def assert_script_nonce(self, response):
        script_policy = next(
            directive
            for directive in response.headers["Content-Security-Policy"].split(";")
            if directive.strip().startswith("script-src ")
        )
        nonces = re.findall(r"'nonce-([^']+)'", script_policy)
        self.assertEqual(len(nonces), 1)
        self.assertContains(response, f'nonce="{nonces[0]}"', count=2, status_code=response.status_code)
