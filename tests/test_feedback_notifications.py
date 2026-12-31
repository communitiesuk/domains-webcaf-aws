"""CS-941: submission, scheduled runs and interruptions. All Notify calls are mocked."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import StringIO
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from freezegun import freeze_time
from requests.exceptions import ConnectTimeout, ReadTimeout

from tests.test_notification import api_error, invalid_response, new_connection_error, transport_error
from webcaf.sentry_scrubbing import scrub_feedback_event, scrub_feedback_span
from webcaf.webcaf.feedback_notifications import (
    Outcome,
    Review,
    Status,
    claim_next_retry,
    outstanding_counts,
    save_notification_outcome,
)
from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, NotifyFailure, NotifyFailureCategory

COMMAND = "retry_feedback_notifications"
SERVICE = "webcaf.webcaf.feedback_notifications"
SEND = f"{SERVICE}.send_notify_email"
TEXT = "Synthetic private feedback 941"
EMAIL = "synthetic941@example.org"
MAILBOX = "test-support@example.org"
SETTINGS = {
    "FEEDBACK_NOTIFY_RETRIES_ENABLED": True,
    "FEEDBACK_NOTIFY_EMAIL": MAILBOX,
    "NOTIFY_API_KEY": "test-key",  # pragma: allowlist secret
    "NOTIFY_FEEDBACK_TEMPLATE_ID": "feedback-template",
    "CACHES": {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
}


def due(**changes):
    values = {
        "text": TEXT,
        "email": EMAIL,
        "submitted_authenticated": False,
        "notification_status": Status.FAILED,
        "notification_failure": "rate_limit",
        "notification_attempt_count": 1,
        "notification_attempted_at": timezone.now() - timedelta(days=1),
        "notification_next_retry_at": timezone.now(),
    }
    return Feedback.objects.create(**(values | changes))


def run_command():
    output = StringIO()
    call_command(COMMAND, stdout=output)
    return json.loads(output.getvalue())


@override_settings(**SETTINGS)
class FeedbackRetriesTest(TestCase):
    def test_empty_scan_completes(self):
        with patch(SEND) as send:
            result = run_command()
        send.assert_not_called()
        self.assertEqual(result["RetryRunCompleted"], 1)
        self.assertEqual(result["RetryAttempts"], 0)
        self.assertEqual(result["ReviewRequired"], 0)

    def test_configuring_notify_does_not_queue_unattempted_feedback(self):
        with patch(SEND) as send:
            with override_settings(NOTIFY_FEEDBACK_TEMPLATE_ID=""):
                response = self.client.post("/public/feedback/", {"feedback": TEXT})
                self.assertRedirects(response, "/public/feedback/sent/")
            result = run_command()
        send.assert_not_called()
        self.assertEqual(result["ReviewRequired"], 1)
        self.assertEqual(result["RetryAttempts"], 0)
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.notification_status, Status.NOT_ATTEMPTED)
        self.assertEqual(feedback.notification_attempt_count, 0)
        self.assertIsNone(feedback.notification_next_retry_at)

    @freeze_time("2026-06-25 13:00:00")
    def test_initial_failure_is_visible_then_retried_once_with_original_personalisation(self):
        with patch("webcaf.webcaf.notification.NotificationsAPIClient") as client:
            send = client.return_value.send_email_notification
            send.side_effect = [api_error(429, "TooManyRequestsError"), {"id": "accepted"}]
            response = self.client.post("/public/feedback/", {"feedback": TEXT, "email": EMAIL})
            self.assertRedirects(response, "/public/feedback/sent/")
            feedback = Feedback.objects.get()
            self.assertEqual(feedback.notification_attempt_count, 1)
            self.assertEqual(feedback.notification_next_retry_at, datetime(2026, 6, 26, tzinfo=UTC))
            self.assertEqual(run_command()["OutstandingFailed"], 1)
            self.assertEqual(send.call_count, 1)
            with freeze_time("2026-06-26 00:00:00"):
                result = run_command()
                self.assertEqual(result["RetryAttempts"], 1)
                self.assertEqual(result["RetryAccepted"], 1)
                self.assertEqual(result["OutstandingFailed"], 0)
                self.assertEqual(run_command()["RetryAttempts"], 0)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args_list[0], send.call_args_list[1])
        self.assertEqual(send.call_args.kwargs["personalisation"]["submitted_at"], "25 June 2026 at 14:00")
        self.assertEqual(send.call_args.kwargs["personalisation"]["submitter"], "Not signed in")
        feedback.refresh_from_db()
        self.assertEqual(feedback.notification_attempt_count, 2)
        self.assertEqual(feedback.notification_status, Status.ACCEPTED)
        self.assertIsNotNone(feedback.notified_at)
        self.assertIsNone(feedback.notification_next_retry_at)
        self.assertIsNone(feedback.notification_claim_token)
        self.assertEqual(feedback.notification_failure, "")

    @freeze_time("2026-12-01 13:00:00")
    def test_admin_only_session_is_not_signed_in_to_webcaf_on_submission_or_retry(self):
        staff = User.objects.create_user(username="staff", email="staff@example.gov.uk", is_staff=True)
        self.client.force_login(staff, backend="django.contrib.auth.backends.ModelBackend")
        failure = NotifyError([NotifyFailure(NotifyFailureCategory.RATE_LIMIT, status_code=429)])
        with patch(SEND, side_effect=[failure, [{"id": "accepted"}]]) as send:
            response = self.client.post("/public/feedback/", {"feedback": TEXT})
            self.assertRedirects(response, "/public/feedback/sent/")
            self.assertIs(Feedback.objects.get().submitted_authenticated, False)
            with freeze_time("2026-12-02 02:00:00"):
                self.assertEqual(run_command()["RetryAccepted"], 1)

        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            self.assertEqual(call.args[1]["submitter"], "Not signed in")

    def test_transient_and_permanent_outcomes_use_the_real_client_error_mapping(self):
        cases = [
            (transport_error(ConnectTimeout()), "connection_failed", Status.FAILED, ""),
            (new_connection_error(), "connection_failed", Status.FAILED, ""),
            (api_error(429, "RateLimitError"), "rate_limit", Status.FAILED, ""),
            (api_error(429, "TooManyRequestsError"), "daily_limit", Status.FAILED, ""),
            (api_error(403), "authentication", Status.FAILED, Review.CORRECTION),
            (api_error(400), "bad_request", Status.FAILED, Review.CORRECTION),
            (api_error(400, "ValidationError"), "validation", Status.FAILED, Review.CORRECTION),
            (api_error(500), "server_error", Status.UNRESOLVED, Review.AMBIGUOUS),
            (api_error(400, "RateLimitError"), "rate_limit", Status.UNRESOLVED, Review.AMBIGUOUS),
            (transport_error(ReadTimeout()), "transport", Status.UNRESOLVED, Review.AMBIGUOUS),
            (invalid_response(), "invalid_response", Status.UNRESOLVED, Review.AMBIGUOUS),
            (RuntimeError(TEXT), "unexpected", Status.UNRESOLVED, Review.AMBIGUOUS),
        ]
        for error, reason, status, review in cases:
            with self.subTest(reason=reason), patch("webcaf.webcaf.notification.NotificationsAPIClient") as client:
                client.return_value.send_email_notification.side_effect = error
                response = self.client.post("/public/feedback/", {"feedback": TEXT, "email": EMAIL})
                self.assertRedirects(response, "/public/feedback/sent/")
                feedback = Feedback.objects.latest("pk")
                self.assertEqual(feedback.notification_status, status)
                self.assertEqual(feedback.notification_failure, reason)
                self.assertEqual(feedback.notification_review_reason, review)
                self.assertEqual(feedback.notification_next_retry_at is None, bool(review))
                client.return_value.send_email_notification.assert_called_once()

    def test_only_due_proven_failures_are_claimed(self):
        now = timezone.now()
        for changes in [
            {"notification_status": Status.ACCEPTED},
            {"notified_at": now},
            {"notification_status": Status.UNRESOLVED},
            {"notification_status": Status.NOT_ATTEMPTED},
            {"submitted_authenticated": None},
            {"notification_next_retry_at": None},
            {"notification_next_retry_at": now + timedelta(days=1)},
            {"notification_attempt_count": 0},
            {"notification_attempt_count": 3},
            {"notification_failure": "transport"},
            {"notification_failure": "unknown"},
            {"notification_review_reason": Review.DISABLED},
            {"notification_claim_token": uuid4()},
            {"notification_claimed_at": now},
        ]:
            due(**changes)
        with patch(SEND) as send:
            self.assertEqual(run_command()["RetryAttempts"], 0)
        send.assert_not_called()

    @freeze_time("2026-12-01 02:00:00")
    def test_retry_limit_includes_initial_send_and_reinvocation_cannot_spend_next_attempt(self):
        row = due()
        failure = NotifyError([NotifyFailure(NotifyFailureCategory.RATE_LIMIT, status_code=429)])
        with patch(SEND, side_effect=failure) as send:
            self.assertEqual(run_command()["RetryFailed"], 1)
            self.assertEqual(run_command()["RetryAttempts"], 0)
            row.refresh_from_db()
            self.assertEqual(row.notification_attempt_count, 2)
            self.assertEqual(row.notification_next_retry_at, datetime(2026, 12, 2, tzinfo=UTC))
            with freeze_time("2026-12-02 02:00:00"):
                result = run_command()
                self.assertEqual(result["ExhaustedNotifications"], 1)
                self.assertEqual(result["ReviewRequired"], 1)
            with freeze_time("2026-12-04 02:00:00"):
                self.assertEqual(run_command()["RetryAttempts"], 0)
        self.assertEqual(send.call_count, 2)
        row.refresh_from_db()
        self.assertEqual(row.notification_attempt_count, 3)
        self.assertEqual(row.notification_review_reason, Review.EXHAUSTED)
        self.assertIsNone(row.notification_next_retry_at)
        self.assertEqual(row.text, TEXT)

    @freeze_time("2026-12-01 02:00:00")
    def test_daily_limit_stops_before_claiming_the_next_submission(self):
        first = due(notification_next_retry_at=timezone.now() - timedelta(hours=1))
        waiting = due(notification_attempt_count=2)
        before = Feedback.objects.filter(pk=waiting.pk).values().get()
        output = StringIO()
        with (
            patch("webcaf.webcaf.notification.NotificationsAPIClient") as client,
            self.assertLogs("webcaf.webcaf.notification", level="ERROR") as logs,
        ):
            send = client.return_value.send_email_notification
            send.side_effect = api_error(429, "TooManyRequestsError", f"{TEXT} {EMAIL} {MAILBOX}")
            with self.assertRaisesMessage(CommandError, "Notify daily quota reached") as error:
                call_command(COMMAND, stdout=output)
            send.assert_called_once()

        first.refresh_from_db()
        self.assertEqual(first.notification_status, Status.FAILED)
        self.assertEqual(first.notification_failure, "daily_limit")
        self.assertEqual(first.notification_attempt_count, 2)
        self.assertEqual(first.notification_next_retry_at, datetime(2026, 12, 2, tzinfo=UTC))
        self.assertEqual(first.notification_review_reason, "")
        self.assertIsNone(first.notification_claim_token)
        self.assertIsNone(first.notification_claimed_at)
        self.assertEqual(Feedback.objects.filter(pk=waiting.pk).values().get(), before)

        result = json.loads(output.getvalue())
        self.assertEqual(result["RetryRunCompleted"], 0)
        self.assertEqual(result["RetryAttempts"], 1)
        self.assertEqual(result["RetryFailed"], 1)
        self.assertEqual(result["RetryAccepted"], 0)
        self.assertEqual(result["RetryUnresolved"], 0)
        self.assertEqual(result["OutstandingFailed"], 2)
        self.assertEqual(result["OutstandingUnresolved"], 0)
        self.assertEqual(result["StaleClaims"], 0)
        self.assertEqual(result["ExhaustedNotifications"], 0)
        self.assertEqual(result["ReviewRequired"], 0)
        for value in (TEXT, EMAIL, MAILBOX):
            self.assertNotIn(value, output.getvalue() + str(logs.output) + str(error.exception))

    @freeze_time("2026-12-01 02:00:00")
    def test_daily_limit_on_final_attempt_marks_exhausted_and_stops(self):
        first = due(notification_attempt_count=2, notification_next_retry_at=timezone.now() - timedelta(hours=1))
        waiting = due()
        before = Feedback.objects.filter(pk=waiting.pk).values().get()
        output = StringIO()
        with patch("webcaf.webcaf.notification.NotificationsAPIClient") as client:
            send = client.return_value.send_email_notification
            send.side_effect = api_error(429, "TooManyRequestsError")
            with self.assertRaisesMessage(CommandError, "Notify daily quota reached"):
                call_command(COMMAND, stdout=output)
            send.assert_called_once()

        first.refresh_from_db()
        self.assertEqual(first.notification_status, Status.FAILED)
        self.assertEqual(first.notification_attempt_count, 3)
        self.assertEqual(first.notification_review_reason, Review.EXHAUSTED)
        self.assertIsNone(first.notification_next_retry_at)
        self.assertIsNone(first.notification_claim_token)
        self.assertIsNone(first.notification_claimed_at)
        self.assertEqual(Feedback.objects.filter(pk=waiting.pk).values().get(), before)
        result = json.loads(output.getvalue())
        self.assertEqual(result["RetryRunCompleted"], 0)
        self.assertEqual(result["RetryFailed"], 1)
        self.assertEqual(result["ExhaustedNotifications"], 1)
        self.assertEqual(result["ReviewRequired"], 1)

    @freeze_time("2026-12-01 02:00:00")
    def test_daily_limit_preserves_progress_and_only_pending_rows_send_after_recovery(self):
        now = timezone.now()
        accepted = due(notification_next_retry_at=now - timedelta(hours=2))
        rejected = due(notification_next_retry_at=now - timedelta(hours=1))
        waiting = due(notification_failure="daily_limit")
        output = StringIO()
        with patch("webcaf.webcaf.notification.NotificationsAPIClient") as client:
            send = client.return_value.send_email_notification
            send.side_effect = [{"id": "accepted"}, api_error(429, "TooManyRequestsError")]
            with self.assertRaisesMessage(CommandError, "Notify daily quota reached"):
                call_command(COMMAND, stdout=output)
            self.assertEqual(send.call_count, 2)

        result = json.loads(output.getvalue())
        self.assertEqual(result["RetryRunCompleted"], 0)
        self.assertEqual(result["RetryAttempts"], 2)
        self.assertEqual(result["RetryAccepted"], 1)
        self.assertEqual(result["RetryFailed"], 1)
        accepted.refresh_from_db()
        rejected.refresh_from_db()
        waiting.refresh_from_db()
        self.assertEqual(accepted.notification_status, Status.ACCEPTED)
        self.assertEqual(rejected.notification_failure, "daily_limit")
        self.assertEqual(waiting.notification_attempt_count, 1)
        self.assertEqual(waiting.notification_next_retry_at, now)

        with freeze_time("2026-12-02 02:00:00"), patch("webcaf.webcaf.notification.NotificationsAPIClient") as client:
            send = client.return_value.send_email_notification
            send.return_value = {"id": "accepted"}
            recovered = run_command()
            self.assertEqual(recovered["RetryRunCompleted"], 1)
            self.assertEqual(recovered["RetryAccepted"], 2)
            self.assertEqual(run_command()["RetryAttempts"], 0)
            self.assertEqual(send.call_count, 2)

        for row, attempts in ((accepted, 2), (rejected, 3), (waiting, 2)):
            row.refresh_from_db()
            self.assertEqual(row.notification_status, Status.ACCEPTED)
            self.assertEqual(row.notification_attempt_count, attempts)
        self.assertEqual(accepted.notified_at, now)

    @freeze_time("2026-12-01 02:00:00")
    def test_ambiguous_daily_limit_and_short_term_rate_limit_do_not_stop_the_scan(self):
        now = timezone.now()
        ambiguous = due(notification_next_retry_at=now - timedelta(hours=2))
        limited = due(notification_next_retry_at=now - timedelta(hours=1))
        last = due()
        with patch("webcaf.webcaf.notification.NotificationsAPIClient") as client:
            client.return_value.send_email_notification.side_effect = [
                api_error(400, "TooManyRequestsError"),
                api_error(429, "RateLimitError"),
                {"id": "accepted"},
            ]
            result = run_command()

        self.assertEqual(result["RetryRunCompleted"], 1)
        self.assertEqual(result["RetryAttempts"], 3)
        ambiguous.refresh_from_db()
        limited.refresh_from_db()
        last.refresh_from_db()
        self.assertEqual(ambiguous.notification_status, Status.UNRESOLVED)
        self.assertEqual(ambiguous.notification_review_reason, Review.AMBIGUOUS)
        self.assertIsNone(ambiguous.notification_next_retry_at)
        self.assertEqual(limited.notification_status, Status.FAILED)
        self.assertEqual(limited.notification_failure, "rate_limit")
        self.assertEqual(limited.notification_next_retry_at, datetime(2026, 12, 2, tzinfo=UTC))
        self.assertEqual(last.notification_status, Status.ACCEPTED)

    def test_mixed_run_is_ordered_and_private_even_when_errors_echo_inputs(self):
        earlier = timezone.now() - timedelta(hours=1)
        due(text="Later", notification_failure="daily_limit")
        due(notification_next_retry_at=earlier, submitted_authenticated=True, email="")
        due(notification_next_retry_at=earlier, notification_failure="connection_failed")
        with (
            patch("webcaf.webcaf.notification.NotificationsAPIClient") as client,
            self.assertLogs("webcaf.webcaf.notification", level="ERROR") as logs,
        ):
            send = client.return_value.send_email_notification
            send.side_effect = [
                {"id": "accepted"},
                api_error(400, "ValidationError", f"{TEXT} {EMAIL}"),
                RuntimeError(f"{TEXT} {EMAIL}"),
            ]
            result = run_command()
        first = send.call_args_list[0].kwargs
        self.assertEqual(first["email_address"], MAILBOX)
        self.assertEqual(first["personalisation"]["submitter"], "Signed in")
        self.assertEqual(first["personalisation"]["reply_email"], "Not given")
        self.assertEqual(send.call_args.kwargs["personalisation"]["feedback"], "Later")
        self.assertEqual(result["RetryAttempts"], 3)
        self.assertEqual(result["RetryAccepted"], 1)
        self.assertEqual(result["RetryFailed"], 1)
        self.assertEqual(result["RetryUnresolved"], 1)
        self.assertEqual(result["OutstandingFailed"], 1)
        self.assertEqual(result["OutstandingUnresolved"], 1)
        self.assertEqual(result["ReviewRequired"], 2)
        for value in (TEXT, EMAIL, MAILBOX):
            self.assertNotIn(value, str(result) + str(logs.output))

    def test_disabled_or_unconfigured_task_fails_before_claiming(self):
        row = due()
        for key in (
            "FEEDBACK_NOTIFY_RETRIES_ENABLED",
            "NOTIFY_API_KEY",
            "NOTIFY_FEEDBACK_TEMPLATE_ID",
            "FEEDBACK_NOTIFY_EMAIL",
        ):
            output = StringIO()
            with (
                self.subTest(key=key),
                override_settings(**{key: False if key.endswith("ENABLED") else ""}),
                patch(SEND) as send,
            ):
                with self.assertRaises(CommandError):
                    call_command(COMMAND, stdout=output)
                self.assertEqual(json.loads(output.getvalue())["RetryRunCompleted"], 0)
                send.assert_not_called()
        row.refresh_from_db()
        self.assertEqual(row.notification_attempt_count, 1)

    def test_client_or_key_failure_stops_the_scan_without_consuming_other_attempts(self):
        first = due()
        other = due()
        output = StringIO()
        with patch("webcaf.webcaf.notification.NotificationsAPIClient", side_effect=ValueError(EMAIL)):
            with self.assertRaisesMessage(CommandError, "client configuration"):
                call_command(COMMAND, stdout=output)
        result = json.loads(output.getvalue())
        self.assertEqual(result["RetryRunCompleted"], 0)
        self.assertEqual(result["RetryFailed"], 1)
        first.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(first.notification_review_reason, Review.CORRECTION)
        self.assertEqual(other.notification_attempt_count, 1)

    def test_database_unavailable_reports_failure_without_inventing_outstanding_totals(self):
        output = StringIO()
        command_module = f"webcaf.webcaf.management.commands.{COMMAND}"
        with (
            patch(f"{command_module}.claim_next_retry", side_effect=DatabaseError(TEXT)),
            patch(f"{command_module}.outstanding_counts", side_effect=DatabaseError(EMAIL)),
            self.assertRaises(CommandError) as error,
        ):
            call_command(COMMAND, stdout=output)
        result = json.loads(output.getvalue())
        self.assertEqual(result["RetryRunCompleted"], 0)
        self.assertNotIn("OutstandingFailed", result)
        for value in (TEXT, EMAIL):
            self.assertNotIn(value, output.getvalue() + str(error.exception))

    def test_stale_claim_and_lost_token_never_authorise_another_send(self):
        row = due()
        claimed = claim_next_retry(timezone.now())
        Feedback.objects.filter(pk=row.pk).update(
            notification_claim_token=uuid4(), notification_claimed_at=timezone.now() - timedelta(hours=1)
        )
        with self.assertRaisesRegex(RuntimeError, "claim lost"):
            save_notification_outcome(claimed, Outcome(Status.ACCEPTED))
        with patch(SEND) as send:
            result = run_command()
        send.assert_not_called()
        self.assertEqual(result["StaleClaims"], 1)
        self.assertEqual(result["OutstandingUnresolved"], 1)
        self.assertEqual(result["ReviewRequired"], 1)

    def test_accepted_initial_send_with_failed_outcome_write_is_never_replayed(self):
        with patch("webcaf.webcaf.notification.NotificationsAPIClient") as client:
            send = client.return_value.send_email_notification
            send.return_value = {"id": "accepted"}
            with patch(f"{SERVICE}.save_notification_outcome", side_effect=DatabaseError(TEXT)) as save:
                response = self.client.post("/public/feedback/", {"feedback": TEXT})
                self.assertRedirects(response, "/public/feedback/sent/")
                self.assertEqual(save.call_args.args[1].status, Status.ACCEPTED)
            with freeze_time(timezone.now() + timedelta(days=1)):
                result = run_command()
            send.assert_called_once()
        self.assertEqual(result["RetryAttempts"], 0)
        self.assertEqual(result["StaleClaims"], 1)
        self.assertEqual(result["ReviewRequired"], 1)
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.notification_status, Status.UNRESOLVED)
        self.assertEqual(feedback.notification_attempt_count, 1)
        self.assertIsNotNone(feedback.notification_claim_token)

    def test_failed_outcome_write_leaves_durable_claim_and_a_safe_partial_summary(self):
        due()
        second = due()
        output = StringIO()

        def persist(feedback, outcome):
            if feedback.pk == second.pk:
                raise DatabaseError(f"{TEXT} {EMAIL}")
            save_notification_outcome(feedback, outcome)

        with patch(SEND) as send, patch(f"{SERVICE}.save_notification_outcome", side_effect=persist):
            with self.assertRaises(CommandError) as error:
                call_command(COMMAND, stdout=output)
            result = json.loads(output.getvalue())
            self.assertEqual(result["RetryRunCompleted"], 0)
            self.assertEqual(result["RetryAttempts"], 2)
            self.assertEqual(result["RetryAccepted"], 1)
            self.assertEqual(run_command()["RetryAttempts"], 0)
            self.assertEqual(send.call_count, 2)
        second.refresh_from_db()
        self.assertIsNotNone(second.notification_claim_token)
        self.assertEqual(second.notification_status, Status.UNRESOLVED)
        self.assertIsNone(error.exception.__context__)
        for value in (TEXT, EMAIL):
            self.assertNotIn(value, output.getvalue() + str(error.exception))

    def test_retry_suppresses_requestless_sentry_events_and_spans_only_during_processing(self):
        due()
        event = {"logentry": {"message": TEXT}, "extra": {"email": EMAIL}}
        span = {"attributes": {"data": EMAIL}}
        captured = []

        def capture(*args, **kwargs):
            captured.extend([scrub_feedback_event(event, {}), scrub_feedback_span(span)])
            raise RuntimeError(TEXT)

        with patch(SEND, side_effect=capture):
            self.assertEqual(run_command()["RetryUnresolved"], 1)
        self.assertEqual(captured, [None, None])
        self.assertEqual(scrub_feedback_event(event, {}), event)
        self.assertEqual(scrub_feedback_span(span), span)


@override_settings(**SETTINGS)
class FeedbackRetryTransactionTest(TransactionTestCase):
    def test_second_worker_sees_committed_claim_while_first_is_contacting_notify(self):
        row = due()
        started = Event()
        finish = Event()
        in_transaction = []

        def wait_for_second_worker(*args, **kwargs):
            in_transaction.append(connection.in_atomic_block)
            started.set()
            finish.wait(timeout=10)

        def worker():
            try:
                return run_command()
            finally:
                connections.close_all()

        with patch(SEND, side_effect=wait_for_second_worker) as send, ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(worker)
            try:
                self.assertTrue(started.wait(timeout=10))
                row.refresh_from_db()
                self.assertIsNotNone(row.notification_claim_token)
                self.assertEqual(run_command()["RetryAttempts"], 0)
            finally:
                finish.set()
            self.assertEqual(first.result()["RetryAccepted"], 1)
            send.assert_called_once()
        self.assertEqual(in_transaction, [False])

    def test_migration_preserves_existing_evidence_and_does_not_queue_old_submissions(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = executor.migrate([("webcaf", "0051_registration_claimant_and_access")]).apps.get_model(
            "webcaf", "Feedback"
        )
        accepted_at = timezone.now()
        accepted = previous.objects.create(text=TEXT, notification_status="accepted", notified_at=accepted_at)
        previous.objects.create(text=TEXT, notification_status="failed", notification_failure="rate_limit")
        previous.objects.create(text=TEXT, notification_status="unresolved")
        unattempted = previous.objects.create(text=TEXT)
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(Feedback.objects.get(pk=accepted.pk).notified_at, accepted_at)
        self.assertEqual(
            Feedback.objects.filter(submitted_authenticated=None, notification_next_retry_at=None).count(), 4
        )
        self.assertEqual(outstanding_counts()["ReviewRequired"], 3)
        with patch(SEND) as send:
            result = run_command()
        send.assert_not_called()
        self.assertEqual(result["RetryAttempts"], 0)
        self.assertEqual(result["ReviewRequired"], 3)
        historical = Feedback.objects.get(pk=unattempted.pk)
        self.assertEqual(historical.notification_status, Status.NOT_ATTEMPTED)
        self.assertEqual(historical.notification_review_reason, "")
        self.assertIsNone(historical.notification_next_retry_at)
