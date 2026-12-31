import json

import sentry_sdk
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.utils import timezone

from webcaf.sentry_scrubbing import feedback_retry_active
from webcaf.webcaf.feedback_notifications import (
    Status,
    claim_next_retry,
    configured,
    outstanding_counts,
    send_claimed_notification,
)
from webcaf.webcaf.notification import NotifyFailureCategory

OUTCOME_METRICS = {
    Status.ACCEPTED: "RetryAccepted",
    Status.FAILED: "RetryFailed",
    Status.UNRESOLVED: "RetryUnresolved",
}


class Command(BaseCommand):
    help = "Process due feedback notifications once and emit aggregate JSON counts."

    def process(self, counts: dict[str, int]) -> str | None:
        if not settings.FEEDBACK_NOTIFY_RETRIES_ENABLED:
            return "Feedback notification retries are disabled"
        if not configured():
            return "Missing feedback notification configuration"
        try:
            validate_email(settings.FEEDBACK_NOTIFY_EMAIL)
        except ValidationError:
            return "Invalid feedback notification mailbox"

        cutoff = timezone.now()
        while feedback := claim_next_retry(cutoff):
            counts["RetryAttempts"] += 1
            outcome = send_claimed_notification(feedback)
            counts[OUTCOME_METRICS[outcome.status]] += 1
            # Service-wide failures would spend the remaining rows' attempts needlessly.
            if outcome.status == Status.FAILED and outcome.failure == NotifyFailureCategory.DAILY_LIMIT:
                return "Notify daily quota reached. Feedback retry scan stopped."
            if outcome.failure in (NotifyFailureCategory.CLIENT_INITIALISATION, NotifyFailureCategory.AUTHENTICATION):
                return "Check feedback notification client configuration"
        return None

    def handle(self, *args, **options):
        counts = {
            "RetryAttempts": 0,
            "RetryAccepted": 0,
            "RetryFailed": 0,
            "RetryUnresolved": 0,
            "RetryRunCompleted": 0,
        }
        # Also isolate breadcrumbs so they cannot leak into later events after the command exits.
        with sentry_sdk.isolation_scope(), feedback_retry_active.set(True):
            try:
                error = self.process(counts)
            except Exception:
                # Never propagate exception messages or frames containing the submission.
                error = "Feedback retry processing failed; check for incomplete claims"
            try:
                counts.update(outstanding_counts())
            except Exception:
                error = error or "Could not read feedback notification totals"
            if error is None:
                counts["RetryRunCompleted"] = 1
            self.stdout.write(json.dumps({"event": "feedback_notification_retries", **counts}))
        if error:
            raise CommandError(error)
