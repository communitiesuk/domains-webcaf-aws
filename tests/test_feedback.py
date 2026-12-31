"""CS-845: the Give feedback form, its validation and the confirmation page."""

import copy
import logging
import re
import time
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, InterfaceError
from django.http import Http404
from django.test import TestCase, override_settings
from django.urls import reverse

from webcaf.logging_filters import ExcludeFeedbackQueriesFilter
from webcaf.middleware import FEEDBACK_RETURNING_SESSION_KEY
from webcaf.sentry_scrubbing import scrub_feedback_event, scrub_feedback_span
from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, NotifyFailure, NotifyFailureCategory

FORM_URL = "/public/feedback/"
SENT_URL = "/public/feedback/sent/"
SEND = "webcaf.webcaf.feedback_notifications.send_notify_email"
LOGGER = "webcaf.webcaf.views.feedback"
BACK_URL = "/public/feedback/back/"
SYSTEMS_PAGE = "webcaf.webcaf.views.system.ViewSystemsView.get_context_data"
HELP_PAGE = "webcaf.webcaf.views.general.GetHelpView.get_context_data"
TEXT = "The save button is hard to find."
EMAIL = "person@example.gov.uk"
notify_on = override_settings(
    NOTIFY_FEEDBACK_TEMPLATE_ID="feedback-template",
    FEEDBACK_NOTIFY_EMAIL="support@example.gov.uk",
    NOTIFY_API_KEY="test-key",  # pragma: allowlist secret
)


LOCAL_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(
    DEBUG=False, CACHES=LOCAL_CACHE, NOTIFY_FEEDBACK_TEMPLATE_ID="", FEEDBACK_NOTIFY_RETRIES_ENABLED=False
)
class FeedbackTestCase(TestCase):
    def setUp(self):
        # Sessions are held in the cache; start each test from an empty one.
        cache.clear()

    def sign_in(self) -> User:
        user = User.objects.create_user(username="person@example.gov.uk", email="person@example.gov.uk")
        # An identity provider session: since CS-510 a Django Admin session cannot open frontend pages.
        self.client.force_login(user)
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
            '<p class="govuk-body">Tell us what worked, what did not, or what is missing. We read every response.</p>',
            html=True,
        )
        self.assertContains(response, ">Your feedback</label>")
        self.assertContains(response, "Do not include personal or security-sensitive information")
        self.assertContains(response, 'data-module="govuk-character-count" data-maxlength="255"')
        self.assertContains(response, "govuk-js-character-count")
        # GOV.UK Frontend finds the count message by the textarea id followed by -info.
        self.assertContains(response, 'id="id_feedback" name="feedback"')
        self.assertContains(response, '<div id="id_feedback-info" class="govuk-hint govuk-character-count__message">')
        self.assertContains(response, 'aria-describedby="id_feedback-info id_feedback-hint"')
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

    def test_form_shown_again_keeps_a_line_break_at_the_start_of_the_feedback(self):
        # A browser drops one line break straight after the opening tag, so one is put there for it to drop.
        response = self.post(feedback="\nSecond line" + "a" * 250)

        self.assertContains(response, ">\n\nSecond line")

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

    def test_empty_feedback_of_only_characters_that_cannot_be_seen_is_rejected(self):
        # Zero-width space, zero-width joiner, byte order mark and a soft hyphen.
        response = self.post(feedback="\u200b\u200d \ufeff\u00ad")

        self.assert_field_error(response, "id_feedback", "Enter your feedback")
        self.assertEqual(Feedback.objects.count(), 0)

    def test_feedback_keeps_a_joiner_that_is_part_of_the_text(self):
        # A zero-width joiner builds some emoji and letters; it stays when there is text around it.
        text = "Good \U0001f468\u200d\U0001f469 work"

        self.post(feedback=text)

        self.assertEqual(Feedback.objects.get().text, text)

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

    def test_limit_counts_spaces_at_the_ends_and_hidden_characters_like_the_page_does(self):
        # Each is 256 on the page, although 255 would be left once it is tidied.
        for text in ["a" * 255 + " ", " " + "a" * 255, "a" * 255 + "\r\n", "a" * 255 + "\x07"]:
            with self.subTest(text=repr(text[:2] + text[-2:])):
                response = self.post(feedback=text)

                self.assert_field_error(response, "id_feedback", "Feedback must be 255 characters or less")
                self.assertEqual(Feedback.objects.count(), 0)

    def test_limit_counts_an_emoji_as_two_characters_like_the_page_does(self):
        # The character count on the page counts as JavaScript does, where this emoji is two.
        response = self.post(feedback="\U0001f600" * 128)

        self.assert_field_error(response, "id_feedback", "Feedback must be 255 characters or less")
        self.assertEqual(Feedback.objects.count(), 0)

    def test_limit_of_255_on_the_page_is_accepted_when_the_text_holds_emoji(self):
        # 127 emoji and one letter: 255 on the page, 128 characters stored.
        text = "\U0001f600" * 127 + "a"

        response = self.post(feedback=text)

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.get().text, text)

    def test_limit_allows_spaces_at_the_ends_within_255_and_stores_the_text_without_them(self):
        response = self.post(feedback="  " + "a" * 252 + " ")

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.get().text, "a" * 252)

    def test_email_in_the_wrong_format_is_rejected_and_nothing_is_stored(self):
        for email in ["not-an-email", "person@", "@example.gov.uk", "person@example", "a b@example.gov.uk"]:
            with self.subTest(email=email):
                response = self.post(email=email)

                self.assert_field_error(
                    response, "id_email", "Enter an email address in the correct format, like name@example.com"
                )
                self.assertContains(response, "The save button is hard to find.")
                self.assertEqual(Feedback.objects.count(), 0)

    def test_email_that_is_far_too_long_shows_its_error_once(self):
        response = self.post(email="a" * 320 + "@example.gov.uk")

        self.assert_field_error(
            response, "id_email", "Enter an email address in the correct format, like name@example.com"
        )
        self.assertEqual(response.content.decode().count('id="id_email-error"'), 1)
        self.assertEqual(response.content.decode().count('<li><a href="#id_email">'), 1)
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

        feedback = Feedback.objects.get()
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.ACCEPTED)
        self.assertEqual(feedback.notification_failure, "")
        self.assertIsNotNone(feedback.notification_attempted_at)
        self.assertEqual(feedback.notified_at, feedback.notification_attempted_at)
        self.assertEqual(feedback.notification_attempt_count, 1)
        self.assertIsNone(feedback.notification_claim_token)
        self.assertIs(feedback.submitted_authenticated, False)

    @notify_on
    def test_notify_email_says_when_the_person_was_signed_in_and_gave_no_email(self):
        self.sign_in()

        with patch(SEND, return_value=[{"id": "notification-id"}]) as send:
            self.post()

        personalisation = send.call_args.args[1]
        self.assertEqual(personalisation["submitter"], "Signed in")
        self.assertEqual(personalisation["reply_email"], "Not given")
        self.assertNotIn(EMAIL, str(personalisation))
        self.assertIs(Feedback.objects.get().submitted_authenticated, True)

    @notify_on
    def test_notify_failure_keeps_the_feedback_and_still_confirms(self):
        failure = NotifyError([NotifyFailure(NotifyFailureCategory.RATE_LIMIT, status_code=429)])

        with patch(SEND, side_effect=failure), self.assertLogs(LOGGER, level="ERROR") as logs:
            response = self.post(email=EMAIL)

        self.assertRedirects(response, SENT_URL)
        feedback = Feedback.objects.get()
        self.assertEqual((feedback.text, feedback.email), (TEXT, EMAIL))
        self.assertIsNone(feedback.notified_at)
        self.assertEqual(
            logs.output,
            [f"ERROR:{LOGGER}:Feedback saved but its email outcome was failed (rate_limit)"],
        )
        # The failure is recorded against the feedback, not only logged.
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.FAILED)
        self.assertEqual(feedback.notification_failure, "rate_limit")
        self.assertEqual(feedback.notification_review_reason, Feedback.ReviewReason.DISABLED)
        self.assertIsNone(feedback.notification_next_retry_at)
        self.assertIsNotNone(feedback.notification_attempted_at)

    @notify_on
    def test_notify_unexpected_error_keeps_the_feedback_and_still_confirms(self):
        with patch(SEND, side_effect=RuntimeError(f"{TEXT} {EMAIL}")), self.assertLogs(LOGGER, level="ERROR") as logs:
            response = self.post(email=EMAIL)

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.count(), 1)
        self.assertIn("(unexpected)", logs.output[0])
        self.assertNotIn(TEXT, logs.output[0])
        self.assertNotIn(EMAIL, logs.output[0])
        # Only the kind of error is recorded, never its message, which can quote the feedback.
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.UNRESOLVED)
        self.assertEqual(feedback.notification_failure, "unexpected")
        self.assertEqual(feedback.notification_review_reason, Feedback.ReviewReason.AMBIGUOUS)

    @notify_on
    def test_notify_outcome_is_not_known_when_notify_accepted_the_email_but_its_reply_could_not_be_read(self):
        """Recorded apart from a failure: the email may have gone, so sending it again could send it twice."""
        unread_reply = NotifyError([NotifyFailure(NotifyFailureCategory.INVALID_RESPONSE, accepted=True)])

        with patch(SEND, side_effect=unread_reply), self.assertLogs(LOGGER, level="ERROR") as logs:
            response = self.post()

        self.assertRedirects(response, SENT_URL)
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.UNRESOLVED)
        self.assertEqual(feedback.notification_failure, "invalid_response")
        self.assertIsNotNone(feedback.notification_attempted_at)
        self.assertIsNone(feedback.notified_at)
        self.assertIn("unresolved (invalid_response)", logs.output[0])

    @notify_on
    def test_notify_outcome_that_cannot_be_recorded_is_logged_and_still_confirms(self):
        with (
            patch(SEND, return_value=[{"id": "notification-id"}]),
            patch("webcaf.webcaf.feedback_notifications.save_notification_outcome", side_effect=DatabaseError(TEXT)),
            self.assertLogs(LOGGER, level="ERROR") as logs,
        ):
            response = self.post()

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("notification outcome could not be recorded", logs.output[0])
        self.assertNotIn(TEXT, logs.output[0])
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.UNRESOLVED)
        self.assertIsNotNone(feedback.notification_claim_token)
        self.assertIsNone(feedback.notification_next_retry_at)

    @override_settings(NOTIFY_FEEDBACK_TEMPLATE_ID="")
    def test_notify_is_not_called_while_the_template_is_not_set(self):
        with patch(SEND) as send:
            response = self.post()

        self.assertRedirects(response, SENT_URL)
        send.assert_not_called()
        feedback = Feedback.objects.get()
        self.assertIsNone(feedback.notified_at)
        # No attempt was made, which is not the same as a failed one.
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.NOT_ATTEMPTED)
        self.assertEqual(feedback.notification_attempt_count, 0)
        self.assertEqual(feedback.notification_review_reason, Feedback.ReviewReason.CONFIGURATION)
        self.assertIsNone(feedback.notification_attempted_at)
        self.assertEqual(feedback.notification_failure, "")

    @notify_on
    @override_settings(NOTIFY_API_KEY="")
    def test_notify_is_not_attempted_without_an_api_key(self):
        """No request can be made without the key, so it is not recorded as a failed attempt."""
        with patch(SEND) as send:
            response = self.post()

        self.assertRedirects(response, SENT_URL)
        send.assert_not_called()
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.notification_status, Feedback.NotificationStatus.NOT_ATTEMPTED)
        self.assertIsNone(feedback.notification_attempted_at)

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
        # The service's error page: a service-problem message advising to try again later.
        self.assertContains(response, "Sorry, the service is unavailable", status_code=500)
        self.assertContains(response, "We are fixing a problem with the service. Try again later.", status_code=500)
        self.assertNotContains(response, "Thank you for your feedback", status_code=500)
        send.assert_not_called()
        self.assertEqual(logs.output, [f"ERROR:{LOGGER}:Feedback could not be saved (DatabaseError)"])
        # The confirmation page stays closed.
        self.assertRedirects(self.client.get(SENT_URL), FORM_URL)

    def test_save_failure_of_any_database_kind_is_handled_the_same_way(self):
        # A closed connection raises InterfaceError, which is not a DatabaseError.
        with (
            patch("webcaf.webcaf.views.feedback.Feedback.objects.create", side_effect=InterfaceError("closed")),
            patch(SEND) as send,
            self.assertLogs(LOGGER, level="ERROR") as logs,
        ):
            response = self.post()

        self.assertEqual(response.status_code, 500)
        self.assertTemplateUsed(response, "500.html")
        send.assert_not_called()
        self.assertIn("Feedback could not be saved (InterfaceError)", logs.output[0])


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

    def test_confirmation_page_closes_when_a_later_submission_is_invalid(self):
        self.post()
        self.assertEqual(self.client.get(SENT_URL).status_code, 200)

        self.post(feedback="")

        self.assertRedirects(self.client.get(SENT_URL), FORM_URL)

    def test_confirmation_page_closes_when_a_later_submission_cannot_be_saved(self):
        self.post()
        self.assertEqual(self.client.get(SENT_URL).status_code, 200)

        with (
            patch.object(Feedback.objects, "create", side_effect=DatabaseError("down")),
            self.assertLogs(LOGGER, level="ERROR"),
        ):
            self.post()

        self.assertRedirects(self.client.get(SENT_URL), FORM_URL)

    def test_confirmation_page_does_not_open_before_feedback_is_sent(self):
        self.assertRedirects(self.client.get(SENT_URL), FORM_URL)

    def test_confirmation_page_closes_when_the_form_is_opened_again(self):
        self.assertEqual(self.client.get(self.post().url).status_code, 200)

        self.client.get(FORM_URL)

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

    def sign_in_again(self) -> User:
        user = User.objects.get_or_create(username="later@example.gov.uk", email="later@example.gov.uk")[0]
        self.client.force_login(user)
        return user

    def send_and_go_back(self, referrer: str | None):
        """Send feedback from a page and press Back to the service."""
        self.assertContains(self.send_from(referrer), self.back_link(BACK_URL), html=True)
        return self.client.get(BACK_URL)

    def test_back_returns_a_signed_in_person_to_the_page_they_came_from(self):
        self.sign_in()

        response = self.send_and_go_back("http://testserver/public/help/?page=2")

        self.assertRedirects(response, "/public/help/?page=2", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/public/help/?page=2").status_code, 200)

    def test_back_goes_to_the_dashboard_when_the_person_may_not_open_the_page(self):
        # A person with no role is refused the systems page.
        self.sign_in()

        with self.assertLogs("django.request", level="WARNING"):
            response = self.send_and_go_back("http://testserver/view-systems/")

            self.assertRedirects(response, "/view-systems/", fetch_redirect_response=False)
            self.assertRedirects(self.client.get("/view-systems/"), "/my-account/", fetch_redirect_response=False)

    def test_back_goes_to_the_dashboard_when_the_page_has_gone(self):
        self.sign_in()
        gone = patch(SYSTEMS_PAGE, side_effect=Http404("gone"))

        with self.assertLogs("django.request", level="WARNING"), gone:
            self.assertEqual(self.client.get("/view-systems/").status_code, 404)
            response = self.send_and_go_back("http://testserver/view-systems/")

            self.assertRedirects(response, "/view-systems/", fetch_redirect_response=False)
            self.assertRedirects(self.client.get("/view-systems/"), "/my-account/", fetch_redirect_response=False)

    def test_back_fallback_is_used_for_that_one_visit_only(self):
        self.sign_in()

        with self.assertLogs("django.request", level="WARNING"):
            self.send_and_go_back("http://testserver/view-systems/")
            self.assertEqual(self.client.get("/view-systems/").status_code, 302)

            # Opening the same page again shows what the service normally shows.
            self.assertEqual(self.client.get("/view-systems/").status_code, 403)

    def test_back_fallback_is_not_used_after_the_page_has_opened_once(self):
        self.sign_in()

        self.send_and_go_back("http://testserver/public/help/")
        self.assertEqual(self.client.get("/public/help/").status_code, 200)

        # The return visit is over, so the same page failing later is shown as it is.
        for error, status in [(Http404("gone"), 404), (PermissionDenied(), 403)]:
            with self.subTest(status=status), self.assertLogs("django.request", level="WARNING"):
                with patch(HELP_PAGE, side_effect=error):
                    self.assertEqual(self.client.get("/public/help/").status_code, status)

    def test_back_fallback_is_not_kept_in_the_session_after_the_return_visit(self):
        self.sign_in()

        self.send_and_go_back("http://testserver/public/help/")
        self.assertIn(FEEDBACK_RETURNING_SESSION_KEY, self.client.session)
        self.client.get("/public/help/")

        self.assertNotIn(FEEDBACK_RETURNING_SESSION_KEY, self.client.session)

    def test_back_fallback_leaves_other_pages_alone(self):
        self.sign_in()

        with self.assertLogs("django.request", level="WARNING"):
            self.send_and_go_back("http://testserver/public/help/")

            # Not the page the person was sent back to.
            self.assertEqual(self.client.get("/view-systems/").status_code, 403)
            self.assertEqual(self.client.get("/no-such-page/").status_code, 404)

    def test_back_fallback_is_not_used_after_a_minute(self):
        self.sign_in()

        with self.assertLogs("django.request", level="WARNING"):
            self.send_and_go_back("http://testserver/view-systems/")
            with patch("webcaf.middleware.time.time", return_value=time.time() + 61):
                self.assertEqual(self.client.get("/view-systems/").status_code, 403)

    def test_back_fallback_is_cleared_when_the_form_is_opened_again(self):
        self.sign_in()

        with self.assertLogs("django.request", level="WARNING"):
            self.send_and_go_back("http://testserver/view-systems/")
            self.client.get(FORM_URL)

            self.assertEqual(self.client.get("/view-systems/").status_code, 403)

    def test_back_step_goes_to_the_start_page_when_signed_out(self):
        self.assertRedirects(self.client.get(BACK_URL), "/")

    def test_back_step_goes_to_the_dashboard_when_the_page_is_not_known(self):
        self.sign_in()

        self.assertRedirects(self.client.get(BACK_URL), "/my-account/", fetch_redirect_response=False)

    def test_back_step_never_redirects_off_the_site(self):
        self.sign_in()
        for page in ["https://example.com/", "//example.com/", "javascript:alert(1)", "http://testserver/admin/"]:
            with self.subTest(page=page):
                session = self.client.session
                session["feedback_return_url"] = page
                session.save()

                self.assertRedirects(self.client.get(BACK_URL), "/my-account/", fetch_redirect_response=False)

    def test_back_never_requests_the_page_before_the_person_does(self):
        self.sign_in()

        with patch(SYSTEMS_PAGE) as view:
            self.send_from("http://testserver/view-systems/")
            self.client.get(BACK_URL)

        view.assert_not_called()

    def test_back_goes_to_the_start_page_when_signed_out(self):
        for referrer in [None, "http://testserver/public/help/", "http://testserver/view-systems/"]:
            with self.subTest(referrer=referrer):
                response = self.send_and_go_back(referrer)

                self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_back_goes_to_the_dashboard_when_signed_in_and_the_page_is_not_known(self):
        self.sign_in()

        response = self.send_and_go_back(None)

        self.assertRedirects(response, "/my-account/", fetch_redirect_response=False)

    def test_back_is_decided_when_it_is_pressed_not_when_the_page_was_shown(self):
        """AC6: return navigation follows the sign-in status at the moment Back to the service is selected."""
        user = self.sign_in()
        with self.subTest("signed out since the page was shown"):
            self.send_from(None)
            self.client.logout()

            self.assertRedirects(self.client.get(BACK_URL), "/", fetch_redirect_response=False)

        with self.subTest("signed out since the page was shown, with a page to return to"):
            self.client.force_login(user)
            self.send_from("http://testserver/public/help/")
            self.client.logout()

            self.assertRedirects(self.client.get(BACK_URL), "/", fetch_redirect_response=False)

        with self.subTest("signed in since the page was shown"):
            self.send_from(None)
            self.sign_in_again()

            self.assertRedirects(self.client.get(BACK_URL), "/my-account/", fetch_redirect_response=False)

    def test_back_treats_a_django_admin_session_as_not_signed_in_to_webcaf(self):
        """Since CS-510 a Django Admin session cannot open frontend pages, so it goes to the start page."""
        staff = User.objects.create_user(username="staff", email="staff@example.gov.uk", is_staff=True)
        self.client.force_login(staff, backend="django.contrib.auth.backends.ModelBackend")

        for referrer in [None, "http://testserver/public/help/"]:
            with self.subTest(referrer=referrer):
                response = self.send_and_go_back(referrer)

                self.assertRedirects(response, "/", fetch_redirect_response=False)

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
                response = self.send_and_go_back(referrer)

                self.assertRedirects(response, "/my-account/", fetch_redirect_response=False)

    def test_back_keeps_the_first_page_when_the_form_is_reloaded_or_fails_validation(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/public/help/"})
        self.post(feedback="")
        self.client.get(FORM_URL, headers={"referer": "http://testserver/public/feedback/"})

        self.assertContains(self.client.get(self.post().url), self.back_link(BACK_URL), html=True)

        self.assertRedirects(self.client.get(BACK_URL), "/public/help/")

    def test_back_forgets_an_earlier_page_when_the_form_is_opened_directly(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/view-systems/"})

        response = self.send_and_go_back(None)

        self.assertRedirects(response, "/my-account/", fetch_redirect_response=False)


class FeedbackAbuseProtectionTest(FeedbackTestCase):
    def test_abuse_form_requires_a_csrf_token(self):
        from django.test import Client

        response = Client(enforce_csrf_checks=True).post(FORM_URL, {"feedback": TEXT})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Feedback.objects.count(), 0)


class FeedbackPrivacyTest(FeedbackTestCase):
    def sentry_event(self, url="https://webcaf.example.gov.uk/public/feedback/"):
        frames = [{"function": "form_valid", "vars": {"form": f"<FeedbackForm {TEXT} {EMAIL}>"}}]
        return {
            "request": {
                "url": url,
                "method": "POST",
                "data": {"feedback": TEXT, "email": EMAIL},
                "headers": {"Host": "webcaf.example.gov.uk"},
            },
            "exception": {"values": [{"type": "RuntimeError", "stacktrace": {"frames": copy.deepcopy(frames)}}]},
            "threads": {"values": [{"stacktrace": {"frames": copy.deepcopy(frames)}}]},
            "breadcrumbs": {"values": [{"category": "query", "message": f"INSERT {TEXT} {EMAIL}"}]},
        }

    def test_privacy_sentry_event_for_a_feedback_page_has_no_feedback_or_email(self):
        for url in [
            "https://webcaf.example.gov.uk/public/feedback/",
            "https://webcaf.example.gov.uk/public/feedback/sent/",
        ]:
            with self.subTest(url=url):
                event = scrub_feedback_event(self.sentry_event(url), {})

                self.assertNotIn(TEXT, str(event))
                self.assertNotIn(EMAIL, str(event))
                # What is needed to find the fault is kept.
                self.assertEqual(event["exception"]["values"][0]["type"], "RuntimeError")
                self.assertEqual(event["exception"]["values"][0]["stacktrace"]["frames"][0]["function"], "form_valid")
                self.assertEqual(event["request"]["method"], "POST")

    def test_privacy_sentry_event_has_no_feedback_or_email_from_the_address(self):
        event = self.sentry_event(
            f"https://webcaf.example.gov.uk/public/feedback/?feedback={TEXT}&email={EMAIL}#{TEXT}"
        )
        event["request"]["query_string"] = f"feedback={TEXT}&email={EMAIL}"

        event = scrub_feedback_event(event, {})

        self.assertNotIn(TEXT, str(event))
        self.assertNotIn(EMAIL, str(event))
        self.assertEqual(event["request"]["url"], "https://webcaf.example.gov.uk/public/feedback/")

    def test_privacy_sentry_event_for_the_address_without_its_last_slash_is_scrubbed(self):
        event = scrub_feedback_event(self.sentry_event("https://webcaf.example.gov.uk/public/feedback"), {})

        self.assertNotIn(TEXT, str(event))
        self.assertNotIn(EMAIL, str(event))

    def test_privacy_sentry_event_has_no_feedback_or_email_from_the_error_message(self):
        event = self.sentry_event()
        event["exception"]["values"][0]["value"] = f"could not encode {TEXT} {EMAIL}"
        event["logentry"] = {"message": f"failed for {TEXT}", "params": [EMAIL]}
        event["message"] = f"failed for {EMAIL}"
        event["extra"] = {"form": f"{TEXT} {EMAIL}"}

        event = scrub_feedback_event(event, {})

        self.assertNotIn(TEXT, str(event))
        self.assertNotIn(EMAIL, str(event))
        self.assertEqual(event["exception"]["values"][0]["type"], "RuntimeError")

    def test_privacy_sentry_span_has_no_feedback_or_email_from_the_address(self):
        query = "feedback=The+save+button&email=person%40example.gov.uk"
        span = {
            "attributes": {
                "http.query": query,
                "url.full": f"https://webcaf.example.gov.uk/public/feedback/?{query}",
                "http.request.method": "GET",
            }
        }
        next_request = {
            "attributes": {
                "url.full": "https://webcaf.example.gov.uk/public/feedback/sent/",
                "http.request.header.referer": [f"https://webcaf.example.gov.uk/public/feedback/?{query}"],
            }
        }

        for scrubbed in (scrub_feedback_span(span), scrub_feedback_span(next_request)):
            self.assertNotIn("save+button", str(scrubbed))
            self.assertNotIn("person%40example.gov.uk", str(scrubbed))
        self.assertEqual(span["attributes"]["url.full"], "https://webcaf.example.gov.uk/public/feedback/")
        self.assertEqual(span["attributes"]["http.request.method"], "GET")

    def test_privacy_sentry_spans_for_other_pages_are_left_alone(self):
        span = {
            "attributes": {"http.query": "page=2", "url.full": "https://webcaf.example.gov.uk/view-systems/?page=2"}
        }

        self.assertEqual(scrub_feedback_span(copy.deepcopy(span)), span)
        self.assertEqual(scrub_feedback_span({}), {})

    def test_privacy_sentry_event_has_no_feedback_or_email_from_the_referer_header(self):
        """The next page a person opens carries the feedback address, query string and all, as its Referer."""
        referer = (
            "https://webcaf.example.gov.uk/public/feedback/?feedback=The+save+button&email=person%40example.gov.uk"
        )
        for url in [
            "https://webcaf.example.gov.uk/public/help/",
            "https://webcaf.example.gov.uk/public/feedback/sent/",
        ]:
            for header in ["Referer", "referer"]:
                with self.subTest(url=url, header=header):
                    event = {"request": {"url": url, "headers": {header: referer, "Host": "webcaf.example.gov.uk"}}}

                    event = scrub_feedback_event(event, {})

                    self.assertNotIn("save+button", str(event))
                    self.assertNotIn("person%40example.gov.uk", str(event))
                    self.assertEqual(
                        event["request"]["headers"][header], "https://webcaf.example.gov.uk/public/feedback/"
                    )
                    self.assertEqual(event["request"]["headers"]["Host"], "webcaf.example.gov.uk")

    def test_privacy_sentry_events_for_other_pages_are_left_alone(self):
        event = self.sentry_event("https://webcaf.example.gov.uk/my-account/")

        self.assertEqual(scrub_feedback_event(copy.deepcopy(event), {}), event)

    def test_privacy_sentry_scrubbing_copes_with_events_that_have_no_request(self):
        for event in [{}, {"request": None}, {"request": {"url": None}}, {"exception": None, "request": {}}]:
            with self.subTest(event=event):
                self.assertEqual(scrub_feedback_event(copy.deepcopy(event), {}), event)

    def test_privacy_sentry_is_configured_to_scrub_feedback_events(self):
        import inspect

        import webcaf.settings

        source = inspect.getsource(webcaf.settings)

        self.assertIn("return scrub_feedback_event(event, hint)", source)
        self.assertIn("before_send=scrub_headers", source)
        self.assertIn("return scrub_feedback_span(span)", source)
        self.assertIn("before_send_span=scrub_span_headers", source)

    def test_privacy_nothing_logged_holds_the_feedback_or_email_while_the_template_is_not_set(self):
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.post(email=EMAIL)

        self.assertIn("no email sent", logs.output[0])
        self.assertFalse([line for line in logs.output if TEXT in line or EMAIL in line])

    @notify_on
    def test_privacy_nothing_logged_for_a_submission_holds_the_feedback_or_email(self):
        records = []

        class Collect(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Collect(level=logging.DEBUG)
        root = logging.getLogger()
        previous_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, previous_level)
        self.addCleanup(root.removeHandler, handler)

        failure = NotifyError([NotifyFailure(NotifyFailureCategory.SERVER_ERROR, status_code=500)])
        with patch(SEND, side_effect=failure):
            self.post(email=EMAIL)
            self.post(feedback="", email=EMAIL)
        with patch(SEND, return_value=[{"id": "notification-id"}]):
            self.client.get(self.post(email=EMAIL).url)

        self.assertTrue(any("saved but its email" in message for message in records))
        self.assertFalse([message for message in records if TEXT in message or EMAIL in message])

    def test_privacy_sql_for_the_feedback_table_is_withheld_from_the_debug_log(self):
        insert = logging.makeLogRecord(
            {"msg": '(0.001) INSERT INTO "webcaf_feedback" ("text") VALUES (%s); args=%s', "args": ("%s", (TEXT,))}
        )
        other = logging.makeLogRecord({"msg": 'SELECT "webcaf_organisation"."id"', "args": ()})

        self.assertFalse(ExcludeFeedbackQueriesFilter().filter(insert))
        self.assertTrue(ExcludeFeedbackQueriesFilter().filter(other))

    def test_privacy_database_logger_and_handler_withhold_feedback_sql(self):
        from django.conf import settings

        self.assertIn("exclude_feedback_queries", settings.LOGGING["loggers"]["django.db.backends"]["filters"])
        self.assertIn("exclude_feedback_queries", settings.LOGGING["handlers"]["database_console"]["filters"])

    def test_privacy_feedback_is_never_put_in_a_web_address(self):
        self.assertEqual(self.client.get(FORM_URL, {"feedback": TEXT}).status_code, 200)
        self.assertEqual(Feedback.objects.count(), 0)

        response = self.post(email=EMAIL)

        self.assertEqual(response.url, SENT_URL)
        self.assertContains(self.client.get(FORM_URL), '<form method="post" novalidate>')

    def test_privacy_analytics_scripts_never_hold_the_feedback_or_email(self):
        for analytics_id in ["G-XXXXXXXXXX", "GTM-TEST"]:
            with (
                self.subTest(analytics_id=analytics_id),
                patch.dict("os.environ", {"GOOGLE_ANALYTICS_ID": analytics_id}),
            ):
                error_page = self.post(feedback=TEXT + "a" * 255, email=EMAIL)
                confirmation = self.client.get(self.post(email=EMAIL).url)

                for response in [error_page, confirmation]:
                    content = response.content.decode()
                    scripts = "".join(re.findall(r"<script\b.*?</script>|<noscript\b.*?</noscript>", content, re.S))
                    self.assertIn(analytics_id, scripts)
                    self.assertNotIn(TEXT, scripts)
                    self.assertNotIn(EMAIL, scripts)
                self.assertNotIn(TEXT, confirmation.content.decode())
                self.assertNotIn(EMAIL, confirmation.content.decode())

    def test_privacy_analytics_page_id_is_the_route_name(self):
        with patch.dict("os.environ", {"GOOGLE_ANALYTICS_ID": "G-XXXXXXXXXX"}):
            response = self.client.get(FORM_URL)

        self.assertEqual(response.context["GOOGLE_ANALYTICS_PAGE_ID"], "feedback")

    def test_privacy_admin_and_string_form_do_not_show_the_feedback(self):
        feedback = Feedback.objects.create(text=TEXT, email=EMAIL)

        self.assertEqual(str(feedback), f"Feedback {feedback.pk}")
