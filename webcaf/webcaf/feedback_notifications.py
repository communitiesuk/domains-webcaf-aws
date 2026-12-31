"""Store a claim before each support email. Only a confirmed rejection can schedule another."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from webcaf.webcaf.models import Feedback
from webcaf.webcaf.notification import NotifyError, NotifyFailureCategory, send_notify_email

Status = Feedback.NotificationStatus
Review = Feedback.ReviewReason
MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=15)
RETRYABLE = (
    NotifyFailureCategory.CONNECTION_FAILED,
    NotifyFailureCategory.RATE_LIMIT,
    NotifyFailureCategory.DAILY_LIMIT,
)


def configured() -> bool:
    return all(
        value and value.strip()
        for value in (settings.NOTIFY_API_KEY, settings.NOTIFY_FEEDBACK_TEMPLATE_ID, settings.FEEDBACK_NOTIFY_EMAIL)
    )


def claim_fields(attempt: int) -> dict:
    # A crash, even after acceptance, must leave an unresolved attempt, never a due failure.
    now = timezone.now()
    return {
        "notification_claim_token": uuid4(),
        "notification_claimed_at": now,
        "notification_attempt_count": attempt,
        "notification_attempted_at": now,
        "notification_status": Status.UNRESOLVED,
        "notification_failure": "",
        "notification_next_retry_at": None,
    }


def initial_notification_fields() -> dict:
    """Reserve the original attempt in the same insert that stores the submission."""
    if not configured():
        return {"notification_review_reason": Review.CONFIGURATION}
    return claim_fields(1)


@transaction.atomic(durable=True)
def claim_next_retry(cutoff: datetime) -> Feedback | None:
    """Lock and commit just one claim at a time. Never hold a lock during a network request."""
    feedback = (
        Feedback.objects.select_for_update(skip_locked=True)
        .filter(
            notification_status=Status.FAILED,
            notified_at__isnull=True,
            submitted_authenticated__isnull=False,
            notification_failure__in=RETRYABLE,
            notification_review_reason="",
            notification_next_retry_at__lte=cutoff,
            notification_attempt_count__gt=0,
            notification_attempt_count__lt=MAX_ATTEMPTS,
            notification_claim_token__isnull=True,
            notification_claimed_at__isnull=True,
        )
        .order_by("notification_next_retry_at", "pk")
        .first()
    )
    if feedback is None:
        return None
    fields = claim_fields(feedback.notification_attempt_count + 1)
    for name, value in fields.items():
        setattr(feedback, name, value)
    feedback.save(update_fields=fields.keys())
    return feedback


@dataclass(frozen=True)
class Outcome:
    status: Status
    failure: str = ""
    review: str = ""
    retry_at: datetime | None = None


def failed_outcome(error: NotifyError, attempt: int) -> Outcome:
    # This journey has exactly one recipient. Unexpected or mixed results are unsafe to replay.
    if error.accepted_count or error.accepted_without_response_count or error.failed_count != 1:
        return Outcome(Status.UNRESOLVED, NotifyFailureCategory.INVALID_RESPONSE, Review.AMBIGUOUS)
    category = error.categories[0]
    if category in (NotifyFailureCategory.DAILY_LIMIT, NotifyFailureCategory.RATE_LIMIT) and error.status_code != 429:
        return Outcome(Status.UNRESOLVED, category, Review.AMBIGUOUS)
    if category in RETRYABLE:
        if attempt >= MAX_ATTEMPTS:
            return Outcome(Status.FAILED, category, Review.EXHAUSTED)
        if not settings.FEEDBACK_NOTIFY_RETRIES_ENABLED:
            return Outcome(Status.FAILED, category, Review.DISABLED)
        # Notify's daily quota resets at midnight UTC. The scheduler owns the off-peak hour.
        tomorrow = timezone.now().astimezone(UTC).date() + timedelta(days=1)
        return Outcome(Status.FAILED, category, retry_at=datetime.combine(tomorrow, time.min, UTC))
    if category in (
        NotifyFailureCategory.AUTHENTICATION,
        NotifyFailureCategory.BAD_REQUEST,
        NotifyFailureCategory.CLIENT_INITIALISATION,
        NotifyFailureCategory.VALIDATION,
    ):
        return Outcome(Status.FAILED, category, Review.CORRECTION)
    return Outcome(Status.UNRESOLVED, category, Review.AMBIGUOUS)


def save_notification_outcome(feedback: Feedback, outcome: Outcome) -> None:
    now = timezone.now()
    updated = Feedback.objects.filter(
        pk=feedback.pk,
        notification_claim_token=feedback.notification_claim_token,
        notification_status=Status.UNRESOLVED,
        notified_at__isnull=True,
    ).update(
        notification_status=outcome.status,
        notification_attempted_at=now,
        notification_failure=outcome.failure,
        notified_at=now if outcome.status == Status.ACCEPTED else None,
        notification_review_reason=outcome.review,
        notification_next_retry_at=outcome.retry_at,
        notification_claim_token=None,
        notification_claimed_at=None,
    )
    if updated != 1:
        raise RuntimeError("Feedback notification claim lost")


def send_claimed_notification(feedback: Feedback) -> Outcome:
    """Called once by the owner of a committed claim. Persistence failures reach the caller."""
    if feedback.notification_claim_token is None or feedback.submitted_authenticated is None:
        raise ValueError("Missing feedback notification claim or submission context")
    personalisation = {
        "feedback": feedback.text,
        "reply_email": feedback.email or "Not given",
        "submitter": "Signed in" if feedback.submitted_authenticated else "Not signed in",
        "submitted_at": feedback.created_at.astimezone(ZoneInfo("Europe/London")).strftime("%d %B %Y at %H:%M"),
    }
    try:
        send_notify_email(
            [settings.FEEDBACK_NOTIFY_EMAIL], personalisation, settings.NOTIFY_FEEDBACK_TEMPLATE_ID, max_retries=0
        )
    except NotifyError as error:
        outcome = failed_outcome(error, feedback.notification_attempt_count)
    except Exception:
        outcome = Outcome(Status.UNRESOLVED, NotifyFailureCategory.UNEXPECTED, Review.AMBIGUOUS)
    else:
        outcome = Outcome(Status.ACCEPTED)
    save_notification_outcome(feedback, outcome)
    return outcome


def stale_claims() -> Q:
    return Q(notification_claimed_at__lte=timezone.now() - STALE_AFTER)


def needs_review(stale: Q) -> Q:
    # Older rows may lack an outcome because an accepted send could not be recorded.
    return (
        ~Q(notification_review_reason="")
        | Q(notification_status=Status.NOT_ATTEMPTED)
        | Q(notification_status=Status.FAILED, notification_next_retry_at=None)
        | Q(notification_status=Status.UNRESOLVED, notification_claim_token=None)
        | (Q(notified_at__isnull=False) & ~Q(notification_status=Status.ACCEPTED))
        | stale
    )


def outstanding_counts() -> dict[str, int]:
    """Include initial attempts, historical failures and stale claims, excluding active sends."""
    stale = stale_claims()
    unresolved = Q(notification_status=Status.UNRESOLVED) & (Q(notification_claim_token=None) | stale)
    return Feedback.objects.aggregate(
        OutstandingFailed=Count("pk", filter=Q(notification_status=Status.FAILED)),
        OutstandingUnresolved=Count("pk", filter=unresolved),
        ExhaustedNotifications=Count("pk", filter=Q(notification_review_reason=Review.EXHAUSTED)),
        StaleClaims=Count("pk", filter=stale),
        ReviewRequired=Count("pk", filter=needs_review(stale)),
    )
