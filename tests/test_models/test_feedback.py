from django.core.exceptions import ValidationError
from django.db import DataError, transaction
from django.test import TestCase

from webcaf.webcaf.models import Feedback


class FeedbackModelTest(TestCase):
    def test_stores_feedback_with_only_the_text(self):
        feedback = Feedback.objects.create(text="The save button is hard to find.")

        feedback.refresh_from_db()
        self.assertEqual(feedback.text, "The save button is hard to find.")
        self.assertEqual(feedback.email, "")
        self.assertIsNotNone(feedback.created_at)
        self.assertIsNone(feedback.notified_at)

    def test_starts_with_no_notification_attempt_recorded(self):
        feedback = Feedback.objects.create(text="The save button is hard to find.")

        feedback.refresh_from_db()
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.NOT_ATTEMPTED)
        self.assertIsNone(feedback.notification_attempted_at)
        self.assertEqual(feedback.notification_failure, "")

    def test_notification_status_values(self):
        self.assertEqual(set(Feedback.NotificationStatus.values), {"not_attempted", "accepted", "failed", "unresolved"})

    def test_stores_optional_email(self):
        feedback = Feedback.objects.create(text="Useful.", email="person@example.gov.uk")

        feedback.refresh_from_db()
        self.assertEqual(feedback.email, "person@example.gov.uk")

    def test_accepts_exactly_255_characters(self):
        feedback = Feedback(text="a" * Feedback.MAX_LENGTH)

        feedback.full_clean()
        feedback.save()

        self.assertEqual(len(Feedback.objects.get(pk=feedback.pk).text), 255)

    def test_validation_rejects_256_characters(self):
        with self.assertRaises(ValidationError) as raised:
            Feedback(text="a" * (Feedback.MAX_LENGTH + 1)).full_clean()

        self.assertIn("text", raised.exception.message_dict)

    def test_database_rejects_256_characters(self):
        with self.assertRaises(DataError), transaction.atomic():
            Feedback.objects.create(text="a" * (Feedback.MAX_LENGTH + 1))

        self.assertEqual(Feedback.objects.count(), 0)

    def test_validation_rejects_empty_text_and_invalid_email(self):
        with self.assertRaises(ValidationError) as raised:
            Feedback(text="", email="not-an-email").full_clean()

        self.assertEqual(set(raised.exception.message_dict), {"text", "email"})

    def test_string_form_never_contains_the_text_or_email(self):
        feedback = Feedback.objects.create(text="secret words", email="person@example.gov.uk")

        self.assertEqual(str(feedback), f"Feedback {feedback.pk}")
        self.assertNotIn("secret words", repr(feedback))
        self.assertNotIn("person@example.gov.uk", repr(feedback))

    def test_newest_feedback_is_listed_first(self):
        first = Feedback.objects.create(text="first")
        second = Feedback.objects.create(text="second")

        self.assertEqual(list(Feedback.objects.all()), [second, first])

    def test_has_no_history_table(self):
        self.assertFalse(hasattr(Feedback, "history"))
