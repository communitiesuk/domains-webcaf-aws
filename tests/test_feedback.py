"""CS-845: the Give feedback form, its validation and the confirmation page."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse

from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, NotifyFailure, NotifyFailureCategory

FORM_URL = "/feedback/"
SENT_URL = "/feedback/sent/"
SEND = "webcaf.webcaf.views.feedback.send_notify_email"
LOGGER = "webcaf.webcaf.views.feedback"
TEXT = "The save button is hard to find."
EMAIL = "person@example.gov.uk"
notify_on = override_settings(NOTIFY_FEEDBACK_TEMPLATE_ID="feedback-template", FEEDBACK_NOTIFY_EMAIL="support@example.gov.uk")


@override_settings(DEBUG=False)
class FeedbackTestCase(TestCase):
    def sign_in(self) -> User:
        user = User.objects.create_user(username="person@example.gov.uk", email="person@example.gov.uk")
        self.client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        return user

    def post(self, feedback=TEXT, **data):
        return self.client.post(FORM_URL, {"feedback": feedback, "email": "", **data})

    def assert_field_error(self, response, field_id: str, message: str):
        """The message is in the error summary, linked to the field, and on the field."""
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "feedback/form.html")
        self.assertContains(response, '<h2 class="govuk-error-summary__title">There is a problem</h2>', html=True)
        self.assertContains(response, f'<li><a href="#{field_id}">{message}</a></li>', html=True)
        self.assertContains(response, f'<span class="govuk-visually-hidden">Error:</span> {message}')
        self.assertContains(response, "<title>Error: Give feedback on this service")


class FeedbackFormPageTest(FeedbackTestCase):
    def assert_form_page(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "feedback/form.html")
        self.assertContains(response, '<h1 class="govuk-heading-l">Give feedback on this service</h1>', html=True)
        self.assertContains(
            response,
            '<p class="govuk-body">Tell us what worked, what did not, or what is missing. '
            "We read every response.</p>",
            html=True,
        )
        self.assertContains(response, ">Your feedback</label>")
        self.assertContains(response, "Do not include personal or security-sensitive information")
        self.assertContains(response, 'data-module="govuk-character-count" data-maxlength="255"')
        self.assertContains(response, "govuk-js-character-count")
        self.assertContains(response, "You can enter up to 255 characters")
        self.assertContains(response, ">Email address (optional)</label>")
        self.assertContains(response, "If you would like us to reply")
        self.assertContains(
            response,
            '<button type="submit" class="govuk-button" data-module="govuk-button">Send feedback</button>',
            html=True,
        )
        self.assertContains(response, '<form method="post" novalidate>')
        self.assertNotContains(response, "govuk-error-summary")

    def test_form_page_opens_when_signed_out(self):
        response = self.client.get(FORM_URL)

        self.assert_form_page(response)

    def test_form_page_opens_when_signed_in(self):
        self.sign_in()

        response = self.client.get(FORM_URL)

        self.assert_form_page(response)

    @override_settings(ENABLED_2FA=True)
    def test_form_page_opens_for_a_signed_in_person_who_has_not_passed_two_factor(self):
        self.sign_in()

        response = self.client.get(FORM_URL)

        self.assert_form_page(response)

    def test_form_url_name(self):
        self.assertEqual(reverse("feedback"), FORM_URL)
        self.assertEqual(reverse("feedback-sent"), SENT_URL)


class FeedbackValidationTest(FeedbackTestCase):
    def test_empty_feedback_shows_the_error_and_stores_nothing(self):
        response = self.post(feedback="")

        self.assert_field_error(response, "id_feedback", "Enter your feedback")
        self.assertEqual(Feedback.objects.count(), 0)

    def test_empty_feedback_of_only_spaces_and_line_breaks_is_rejected(self):
        response = self.post(feedback="  \r\n \t ")

        self.assert_field_error(response, "id_feedback", "Enter your feedback")
        self.assertEqual(Feedback.objects.count(), 0)

    def test_empty_feedback_keeps_the_email_that_was_typed(self):
        response = self.post(feedback="", email="person@example.gov.uk")

        self.assertContains(response, 'value="person@example.gov.uk"')

    def test_limit_of_255_characters_exactly_is_accepted(self):
        response = self.post(feedback="a" * 255)

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(len(Feedback.objects.get().text), 255)

    def test_limit_exceeded_by_one_character_is_rejected_and_the_text_is_kept(self):
        response = self.post(feedback="a" * 256)

        self.assert_field_error(response, "id_feedback", "Feedback must be 255 characters or less")
        self.assertContains(response, "a" * 256)
        self.assertEqual(Feedback.objects.count(), 0)

    def test_limit_counts_a_line_break_as_one_character_like_the_page_does(self):
        # 251 characters and 4 line breaks: 255 on the page, 259 as the browser submits it.
        text = "\r\n".join(["a" * 51, "b" * 50, "c" * 50, "d" * 50, "e" * 50])

        response = self.post(feedback=text)

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.get().text, text.replace("\r\n", "\n"))

    def test_email_in_the_wrong_format_is_rejected_and_nothing_is_stored(self):
        for email in ["not-an-email", "person@", "@example.gov.uk", "person@example", "a b@example.gov.uk"]:
            with self.subTest(email=email):
                response = self.post(email=email)

                self.assert_field_error(
                    response, "id_email", "Enter an email address in the correct format, like name@example.com"
                )
                self.assertContains(response, "The save button is hard to find.")
                self.assertEqual(Feedback.objects.count(), 0)

    def test_email_is_optional(self):
        response = self.post(email="")

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.get().email, "")

    def test_email_in_the_correct_format_is_stored(self):
        response = self.post(email="person@example.gov.uk")

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.get().email, "person@example.gov.uk")

    def test_email_and_feedback_errors_are_both_shown(self):
        response = self.post(feedback="", email="not-an-email")

        self.assert_field_error(response, "id_feedback", "Enter your feedback")
        self.assert_field_error(
            response, "id_email", "Enter an email address in the correct format, like name@example.com"
        )

    def test_feedback_is_shown_as_text_and_never_as_markup(self):
        response = self.post(feedback="<script>alert(1)</script>" + "a" * 250)

        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")


class FeedbackSaveAndNotifyTest(FeedbackTestCase):
    @notify_on
    def test_feedback_is_saved_before_notify_is_called(self):
        saved_when_notify_ran = []

        def record_saved_rows(*args, **kwargs):
            saved_when_notify_ran.append(list(Feedback.objects.values_list("text", "email")))
            return [{"id": "notification-id"}]

        with patch(SEND, side_effect=record_saved_rows) as send:
            response = self.post(email=EMAIL)

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(saved_when_notify_ran, [[(TEXT, EMAIL)]])
        send.assert_called_once()
        recipients, personalisation, template_id = send.call_args.args
        self.assertEqual(recipients, ["support@example.gov.uk"])
        self.assertEqual(template_id, "feedback-template")
        self.assertEqual(personalisation["feedback"], TEXT)
        self.assertEqual(personalisation["reply_email"], EMAIL)
        self.assertEqual(personalisation["submitter"], "Not signed in")
        self.assertEqual(send.call_args.kwargs, {"max_retries": 0})

    @notify_on
    def test_notify_success_records_when_the_email_was_accepted(self):
        with patch(SEND, return_value=[{"id": "notification-id"}]):
            self.post()

        self.assertIsNotNone(Feedback.objects.get().notified_at)

    @notify_on
    def test_notify_email_says_when_the_person_was_signed_in_and_gave_no_email(self):
        self.sign_in()

        with patch(SEND, return_value=[{"id": "notification-id"}]) as send:
            self.post()

        personalisation = send.call_args.args[1]
        self.assertEqual(personalisation["submitter"], "Signed in")
        self.assertEqual(personalisation["reply_email"], "Not given")
        self.assertNotIn(EMAIL, str(personalisation))

    @notify_on
    def test_notify_failure_keeps_the_feedback_and_still_confirms(self):
        failure = NotifyError([NotifyFailure(NotifyFailureCategory.SERVER_ERROR, status_code=500)])

        with patch(SEND, side_effect=failure), self.assertLogs(LOGGER, level="ERROR") as logs:
            response = self.post(email=EMAIL)

        self.assertRedirects(response, SENT_URL)
        feedback = Feedback.objects.get()
        self.assertEqual((feedback.text, feedback.email), (TEXT, EMAIL))
        self.assertIsNone(feedback.notified_at)
        self.assertEqual(
            logs.output,
            [f"ERROR:{LOGGER}:Feedback {feedback.pk} saved but its email to the support mailbox failed (server_error)"],
        )

    @notify_on
    def test_notify_unexpected_error_keeps_the_feedback_and_still_confirms(self):
        with patch(SEND, side_effect=RuntimeError(f"{TEXT} {EMAIL}")), self.assertLogs(LOGGER, level="ERROR") as logs:
            response = self.post(email=EMAIL)

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.count(), 1)
        self.assertIn("(RuntimeError)", logs.output[0])
        self.assertNotIn(TEXT, logs.output[0])
        self.assertNotIn(EMAIL, logs.output[0])

    @override_settings(NOTIFY_FEEDBACK_TEMPLATE_ID="")
    def test_notify_is_not_called_while_the_template_is_not_set(self):
        with patch(SEND) as send:
            response = self.post()

        self.assertRedirects(response, SENT_URL)
        send.assert_not_called()
        self.assertIsNone(Feedback.objects.get().notified_at)

    @notify_on
    def test_notify_is_not_called_for_invalid_feedback(self):
        with patch(SEND) as send:
            self.post(feedback="")
            self.post(feedback="a" * 256)
            self.post(email="not-an-email")

        send.assert_not_called()
        self.assertEqual(Feedback.objects.count(), 0)

    @notify_on
    def test_save_failure_shows_an_error_and_no_confirmation(self):
        with (
            patch.object(Feedback.objects, "create", side_effect=DatabaseError(f"{TEXT} {EMAIL}")),
            patch(SEND) as send,
            self.assertLogs(LOGGER, level="ERROR") as logs,
        ):
            response = self.post(email=EMAIL)

        self.assertEqual(response.status_code, 500)
        self.assertTemplateUsed(response, "500.html")
        self.assertContains(response, "Sorry, there is a problem with the service", status_code=500)
        self.assertNotContains(response, "Thank you for your feedback", status_code=500)
        send.assert_not_called()
        self.assertEqual(logs.output, [f"ERROR:{LOGGER}:Feedback could not be saved (DatabaseError)"])
        # The confirmation page stays closed.
        self.assertRedirects(self.client.get(SENT_URL), FORM_URL)


class FeedbackConfirmationTest(FeedbackTestCase):
    def test_confirmation_page_text(self):
        response = self.client.get(self.post().url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "feedback/confirmation.html")
        self.assertContains(response, '<h1 class="govuk-panel__title">Thank you for your feedback</h1>', html=True)
        self.assertContains(response, '<div class="govuk-panel__body">We read every response.</div>', html=True)
        self.assertContains(
            response,
            '<p class="govuk-body">If you gave an email address, we may contact you about what you said.</p>',
            html=True,
        )
        self.assertContains(response, ">Back to the service</a>")
        self.assertNotContains(response, TEXT)

    def test_confirmation_page_does_not_open_before_feedback_is_sent(self):
        self.assertRedirects(self.client.get(SENT_URL), FORM_URL)

    def test_confirmation_page_does_not_open_after_invalid_feedback(self):
        self.post(feedback="")

        self.assertRedirects(self.client.get(SENT_URL), FORM_URL)


class FeedbackBackToTheServiceTest(FeedbackTestCase):
    def back_link(self, url: str) -> str:
        return (
            f'<a href="{url}" role="button" draggable="false" class="govuk-button govuk-button--secondary" '
            'data-module="govuk-button">Back to the service</a>'
        )

    def send_from(self, referrer: str | None):
        """Open the form from a page, send feedback and return the confirmation page."""
        headers = {"referer": referrer} if referrer else {}
        self.client.get(FORM_URL, headers=headers)
        return self.client.get(self.post().url)

    def test_back_returns_a_signed_in_person_to_the_page_they_came_from(self):
        self.sign_in()

        response = self.send_from("http://testserver/view-systems/?page=2")

        self.assertContains(response, self.back_link("/view-systems/?page=2"), html=True)
        self.assertEqual(Feedback.objects.get().source_path, "/view-systems/")

    def test_back_goes_to_the_start_page_when_signed_out(self):
        for referrer in [None, "http://testserver/public/help/", "http://testserver/view-systems/"]:
            with self.subTest(referrer=referrer):
                response = self.send_from(referrer)

                self.assertContains(response, self.back_link("/"), html=True)

    def test_back_goes_to_the_dashboard_when_signed_in_and_the_page_is_not_known(self):
        self.sign_in()

        response = self.send_from(None)

        self.assertContains(response, self.back_link("/my-account/"), html=True)
        self.assertEqual(Feedback.objects.get().source_path, "")

    def test_back_never_leaves_the_site_or_goes_to_a_page_that_does_not_exist(self):
        self.sign_in()
        for referrer in [
            "https://example.com/view-systems/",
            "http://testserver.example.com/view-systems/",
            "http://testserver//example.com/",
            "//example.com/view-systems/",
            "/view-systems/",
            "javascript:alert(1)",
            "http://testserver/no-such-page/",
        ]:
            with self.subTest(referrer=referrer):
                response = self.send_from(referrer)

                self.assertContains(response, self.back_link("/my-account/"), html=True)

    def test_back_keeps_the_first_page_when_the_form_is_reloaded_or_fails_validation(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/view-systems/"})
        self.post(feedback="")
        self.client.get(FORM_URL, headers={"referer": "http://testserver/feedback/"})

        response = self.client.get(self.post().url)

        self.assertContains(response, self.back_link("/view-systems/"), html=True)

    def test_back_forgets_an_earlier_page_when_the_form_is_opened_directly(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/view-systems/"})

        response = self.send_from(None)

        self.assertContains(response, self.back_link("/my-account/"), html=True)
