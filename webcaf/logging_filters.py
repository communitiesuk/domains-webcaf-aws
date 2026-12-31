import logging

from webcaf.middleware import log_context
from webcaf.sentry_scrubbing import ADMIN_FEEDBACK_PATH_PREFIX


class ExcludeEmailQueriesFilter(logging.Filter):
    """Do not log SQL/parameters that could contain email addresses.

    With DEBUG enabled Django logs complete inserted rows, including contact
    emails and history records. Withhold the whole query rather than attempt to
    parse every email syntax (including quoted addresses) out of SQL literals.
    """

    def filter(self, record):
        return "@" not in record.getMessage()


class ExcludeRegistrationQueriesFilter(logging.Filter):
    """Debug SQL can include profile details and internal decision comments."""

    def filter(self, record):
        message = record.getMessage().lower()
        return not any(table in message for table in ("webcaf_userprofile", "webcaf_orgregistration"))


class ExcludeFeedbackQueriesFilter(logging.Filter):
    """Do not log SQL for the feedback table: with DEBUG enabled it holds the feedback text."""

    def filter(self, record):
        return "webcaf_feedback" not in record.getMessage()


class ScrubFeedbackAdminRequestFilter(logging.Filter):
    """Keep unexpected admin feedback errors from logging submitted values."""

    def filter(self, record):
        path = getattr(getattr(record, "request", None), "path", "")
        if path.startswith(ADMIN_FEEDBACK_PATH_PREFIX) or path == ADMIN_FEEDBACK_PATH_PREFIX.rstrip("/"):
            # Django's request error records can include an exception message and
            # traceback. Keep the status and route, not the exception contents.
            record.msg = "Feedback admin request: status %s"
            record.args = (getattr(record, "status_code", "unknown"),)
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


class RequestLogFilter(logging.Filter):
    """
    Custom logging filter for enriching log records with contextual information.

    This class is designed to inject user and session-related information
    into log records. It retrieves context from a predefined source and
    attaches relevant details, such as user ID and session ID, enhancing
    the log entry for improved debugging and tracing purposes.

    :ivar user_id: Represents the user ID extracted from the logging context.
    :type user_id: str
    :ivar session_id: Represents the session ID extracted from the logging context.
    :type session_id: str
    """

    def filter(self, record):
        ctx = log_context.get() or {}
        user_id = ctx.get("user_id", "-")
        session_id = ctx.get("session_id", "-")
        record.user_id = user_id
        record.session_id = session_id
        return True
