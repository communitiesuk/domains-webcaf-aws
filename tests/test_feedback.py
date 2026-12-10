"""CS-845: the Give feedback form, its validation and the confirmation page."""

import copy
import logging
import re
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse

from webcaf.logging_filters import ExcludeFeedbackQueriesFilter
from webcaf.sentry_scrubbing import scrub_feedback_event
from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, NotifyFailure, NotifyFailureCategory

FORM_URL = "/public/feedback/"
SENT_URL = "/public/feedback/sent/"
SEND = "webcaf.webcaf.views.feedback.send_notify_email"
LOGGER = "webcaf.webcaf.views.feedback"
PAGE_HANDLER = "webcaf.webcaf.views.feedback._page_handler"
TEXT = "The save button is hard to find."
EMAIL = "person@example.gov.uk"
notify_on = override_settings(
    NOTIFY_FEEDBACK_TEMPLATE_ID="feedback-template", FEEDBACK_NOTIFY_EMAIL="support@example.gov.uk"
)


LOCAL_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


# A high limit, so only the abuse tests meet the rate limit.
@override_settings(DEBUG=False, CACHES=LOCAL_CACHE, FEEDBACK_RATE_LIMIT_PER_CLIENT=1000)
class FeedbackTestCase(TestCase):
    def setUp(self):
        # The rate limit counts in the cache; start each test from zero.
        cache.clear()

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

    def test_back_returns_a_signed_in_person_to_the_page_they_came_from(self):
        self.sign_in()

        response = self.send_from("http://testserver/public/help/?page=2")

        self.assertContains(response, self.back_link("/public/help/?page=2"), html=True)

    def test_back_goes_to_the_dashboard_when_the_person_may_not_open_the_page(self):
        # A person with no role is refused the systems page.
        self.sign_in()

        with self.assertLogs("django.request", level="WARNING"):
            response = self.send_from("http://testserver/view-systems/")

        self.assertContains(response, self.back_link("/my-account/"), html=True)

    def test_back_goes_to_the_dashboard_when_the_page_has_gone(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/public/help/"})
        sent_url = self.post().url

        for status in [404, 302, 500]:
            with self.subTest(status=status), patch(PAGE_HANDLER) as handler:
                handler.return_value.get_response.return_value.status_code = status
                response = self.client.get(sent_url)

                self.assertContains(response, self.back_link("/my-account/"), html=True)

    def test_back_goes_to_the_dashboard_when_the_page_cannot_be_checked(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/public/help/"})
        sent_url = self.post().url

        with patch(PAGE_HANDLER, side_effect=RuntimeError(TEXT)), self.assertLogs(LOGGER, level="WARNING") as logs:
            response = self.client.get(sent_url)

        self.assertContains(response, self.back_link("/my-account/"), html=True)
        self.assertEqual(logs.output, [f"WARNING:{LOGGER}:Feedback return page could not be checked (RuntimeError)"])

    def test_back_checks_the_page_as_the_person_without_posting_anything(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/public/help/?page=2"})
        sent_url = self.post().url

        with patch(PAGE_HANDLER) as handler:
            handler.return_value.get_response.return_value.status_code = 200
            self.client.get(sent_url)

        request = handler.return_value.get_response.call_args.args[0]
        self.assertEqual((request.method, request.path, request.GET["page"]), ("GET", "/public/help/", "2"))
        self.assertEqual(request.COOKIES, {name: cookie.value for name, cookie in self.client.cookies.items()})

    def test_back_goes_to_the_start_page_when_signed_out(self):
        for referrer in [None, "http://testserver/public/help/", "http://testserver/view-systems/"]:
            with self.subTest(referrer=referrer):
                response = self.send_from(referrer)

                self.assertContains(response, self.back_link("/"), html=True)

    def test_back_goes_to_the_dashboard_when_signed_in_and_the_page_is_not_known(self):
        self.sign_in()

        response = self.send_from(None)

        self.assertContains(response, self.back_link("/my-account/"), html=True)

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
        self.client.get(FORM_URL, headers={"referer": "http://testserver/public/help/"})
        self.post(feedback="")
        self.client.get(FORM_URL, headers={"referer": "http://testserver/public/feedback/"})

        response = self.client.get(self.post().url)

        self.assertContains(response, self.back_link("/public/help/"), html=True)

    def test_back_forgets_an_earlier_page_when_the_form_is_opened_directly(self):
        self.sign_in()
        self.client.get(FORM_URL, headers={"referer": "http://testserver/view-systems/"})

        response = self.send_from(None)

        self.assertContains(response, self.back_link("/my-account/"), html=True)


@override_settings(FEEDBACK_RATE_LIMIT_PER_CLIENT=2, FEEDBACK_RATE_LIMIT_TOTAL=100, FEEDBACK_TRUSTED_PROXY_COUNT=2)
class FeedbackAbuseProtectionTest(FeedbackTestCase):
    def post_from(self, forwarded_for: str, **data):
        return self.client.post(
            FORM_URL, {"feedback": TEXT, "email": "", **data}, headers={"x-forwarded-for": forwarded_for}
        )

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 429)
        self.assertTemplateUsed(response, "feedback/too-many.html")
        self.assertContains(response, "You cannot send feedback at the moment", status_code=429)
        self.assertNotContains(response, TEXT, status_code=429)

    @notify_on
    def test_abuse_rate_limit_refuses_feedback_over_the_limit_for_one_address(self):
        with patch(SEND, return_value=[{"id": "notification-id"}]) as send:
            for _ in range(2):
                self.assertRedirects(self.post_from("203.0.113.7, 198.51.100.1"), SENT_URL)
            with self.assertLogs(LOGGER, level="WARNING") as logs:
                response = self.post_from("203.0.113.7, 198.51.100.1")

        self.assert_refused(response)
        self.assertEqual(Feedback.objects.count(), 2)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(logs.output, [f"WARNING:{LOGGER}:Feedback refused: the rate limit was reached"])

    def test_abuse_rate_limit_counts_each_address_separately(self):
        for _ in range(2):
            self.post_from("203.0.113.7, 198.51.100.1")

        self.assertRedirects(self.post_from("203.0.113.8, 198.51.100.1"), SENT_URL)

    def test_abuse_rate_limit_ignores_addresses_the_sender_wrote_into_the_header(self):
        for spoofed in ["10.0.0.1", "10.0.0.2", "10.0.0.3"]:
            response = self.post_from(f"{spoofed}, 203.0.113.7, 198.51.100.1")

        self.assert_refused(response)
        self.assertEqual(Feedback.objects.count(), 2)

    def test_abuse_rate_limit_does_not_trust_a_header_that_skipped_the_proxies(self):
        # One entry where two proxies are expected: the sender wrote it, so it is ignored
        # and every request is counted against the connecting address.
        for spoofed in ["10.0.0.1", "10.0.0.2", "10.0.0.3"]:
            response = self.post_from(spoofed)

        self.assert_refused(response)
        self.assertEqual(Feedback.objects.count(), 2)

    def test_abuse_rate_limit_uses_the_connecting_address_without_the_header(self):
        for _ in range(3):
            response = self.client.post(FORM_URL, {"feedback": TEXT, "email": ""})

        self.assert_refused(response)

    def test_abuse_rate_limit_does_not_count_feedback_that_fails_validation(self):
        for _ in range(5):
            self.post_from("203.0.113.7, 198.51.100.1", feedback="")

        self.assertRedirects(self.post_from("203.0.113.7, 198.51.100.1"), SENT_URL)

    @override_settings(FEEDBACK_RATE_LIMIT_PER_CLIENT=100, FEEDBACK_RATE_LIMIT_TOTAL=3)
    def test_abuse_rate_limit_caps_feedback_from_many_addresses_together(self):
        for last in range(3):
            self.assertRedirects(self.post_from(f"203.0.113.{last}, 198.51.100.1"), SENT_URL)

        self.assert_refused(self.post_from("203.0.113.99, 198.51.100.1"))
        self.assertEqual(Feedback.objects.count(), 3)

    def test_abuse_rate_limit_never_stores_the_address_itself(self):
        self.post_from("203.0.113.7, 198.51.100.1")

        self.assertFalse(any("203.0.113.7" in key for key in cache._cache))

    def test_abuse_rate_limit_allows_feedback_when_the_cache_fails(self):
        with (
            patch("webcaf.webcaf.utils.feedback_limits._count", side_effect=ConnectionError("cache down")),
            self.assertLogs("webcaf.webcaf.utils.feedback_limits", level="WARNING"),
        ):
            response = self.post_from("203.0.113.7, 198.51.100.1")

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.count(), 1)

    @notify_on
    def test_abuse_hidden_field_filled_in_is_confirmed_but_not_stored_or_sent(self):
        with patch(SEND) as send, self.assertLogs(LOGGER, level="INFO") as logs:
            response = self.post(email=EMAIL, contact_reference="https://example.com")

        self.assertRedirects(response, SENT_URL)
        self.assertEqual(Feedback.objects.count(), 0)
        send.assert_not_called()
        self.assertEqual(logs.output, [f"INFO:{LOGGER}:Feedback discarded: the hidden field was filled in"])

    def test_abuse_hidden_field_is_hidden_from_people(self):
        response = self.client.get(FORM_URL)

        self.assertContains(response, '<div class="govuk-visually-hidden" aria-hidden="true">')
        self.assertContains(response, 'name="contact_reference"')
        self.assertContains(response, 'tabindex="-1" autocomplete="off"')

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
            self.post(email=EMAIL, contact_reference="filled")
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
