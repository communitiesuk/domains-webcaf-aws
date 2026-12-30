import json
import os
from datetime import timedelta
from io import StringIO
from unittest import skipUnless

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import send_notify_email

SIMULATED_RECIPIENT = "simulate-delivered@notifications.service.gov.uk"


@skipUnless(
    os.environ.get("RUN_GOVUK_NOTIFY_INTEGRATION_TESTS") == "true",
    "requires dedicated GOV.UK Notify test credentials",
)
class GovUkNotifyIntegrationTest(SimpleTestCase):
    def test_sends_notification_using_test_credentials(self):
        api_key = os.environ.get("NOTIFY_INTEGRATION_API_KEY")
        template_id = os.environ.get("NOTIFY_INTEGRATION_TEMPLATE_ID")
        self.assertTrue(api_key, "NOTIFY_INTEGRATION_API_KEY must be configured")
        self.assertTrue(template_id, "NOTIFY_INTEGRATION_TEMPLATE_ID must be configured")

        with override_settings(
            NOTIFY_API_KEY=api_key,
            NOTIFY_API_TIMEOUT_SECONDS=10,
        ):
            responses = send_notify_email(
                email_addresses=[SIMULATED_RECIPIENT],
                personalisation_data={},
                template_id=template_id,
                max_retries=0,
            )

        self.assertTrue(responses[0].get("id"))


@skipUnless(
    os.environ.get("RUN_GOVUK_NOTIFY_INTEGRATION_TESTS") == "true"
    and os.environ.get("NOTIFY_INTEGRATION_FEEDBACK_TEMPLATE_ID"),
    "requires a dedicated GOV.UK Notify feedback test template and test key",
)
class FeedbackNotifyIntegrationTest(TestCase):
    def test_notify_accepts_a_synthetic_retry_once(self):
        api_key = os.environ.get("NOTIFY_INTEGRATION_API_KEY")
        self.assertTrue(api_key, "NOTIFY_INTEGRATION_API_KEY must be configured")
        self.assertFalse(Feedback.objects.exists(), "The integration test requires an empty feedback table")
        now = timezone.now()
        feedback = Feedback.objects.create(
            text="Synthetic feedback retry test",
            submitted_authenticated=False,
            notification_status=Feedback.NotificationStatus.FAILED,
            notification_failure="rate_limit",
            notification_attempt_count=1,
            notification_attempted_at=now - timedelta(days=1),
            notification_next_retry_at=now,
        )
        with override_settings(
            NOTIFY_API_KEY=api_key,
            NOTIFY_FEEDBACK_TEMPLATE_ID=os.environ["NOTIFY_INTEGRATION_FEEDBACK_TEMPLATE_ID"],
            FEEDBACK_NOTIFY_EMAIL=SIMULATED_RECIPIENT,
            FEEDBACK_NOTIFY_RETRIES_ENABLED=True,
        ):
            first, second = StringIO(), StringIO()
            call_command("retry_feedback_notifications", stdout=first)
            call_command("retry_feedback_notifications", stdout=second)
        self.assertEqual(json.loads(first.getvalue())["RetryAccepted"], 1)
        self.assertEqual(json.loads(second.getvalue())["RetryAttempts"], 0)
        feedback.refresh_from_db()
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.ACCEPTED)
        self.assertIsNotNone(feedback.notified_at)
        self.assertEqual(feedback.notification_attempt_count, 2)
