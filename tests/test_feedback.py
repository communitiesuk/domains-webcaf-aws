"""CS-845: the Give feedback form, its validation and the confirmation page."""

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from webcaf.webcaf.models import Feedback

FORM_URL = "/feedback/"
SENT_URL = "/feedback/sent/"


@override_settings(DEBUG=False)
class FeedbackTestCase(TestCase):
    def sign_in(self) -> User:
        user = User.objects.create_user(username="person@example.gov.uk", email="person@example.gov.uk")
        self.client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        return user

    def post(self, feedback="The save button is hard to find.", **data):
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
