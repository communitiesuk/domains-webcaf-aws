"""Limit how often feedback can be sent, using the cache. No new dependency."""

import hashlib
import hmac
import logging

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest

logger = logging.getLogger(__name__)

KEY_PREFIX = "feedback-rate"


def client_address(request: HttpRequest) -> str:
    """
    The address the request came from.

    Each trusted proxy in front of the application appends the address it
    received the request from to X-Forwarded-For, so the client is counted from
    the right. Entries further left are written by the client and are not trusted.
    A header with fewer entries than there are proxies did not come through
    them, so every entry may be the client's own: the connecting address is used.
    """
    forwarded = [part.strip() for part in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
    proxies = settings.FEEDBACK_TRUSTED_PROXY_COUNT
    if 0 < proxies <= len(forwarded):
        return forwarded[-proxies]
    return request.META.get("REMOTE_ADDR", "")


def _count(key: str) -> int:
    cache.add(key, 0, timeout=settings.FEEDBACK_RATE_LIMIT_WINDOW_SECONDS)
    try:
        return cache.incr(key)
    except ValueError:
        # The key expired between the two calls.
        cache.add(key, 1, timeout=settings.FEEDBACK_RATE_LIMIT_WINDOW_SECONDS)
        return 1


def submission_allowed(request: HttpRequest) -> bool:
    """
    Count this submission and say whether it is within the limits.

    Two limits apply in each window: one for each client address and one for
    the whole service, which protects the database and the support mailbox when
    submissions come from many addresses. If the cache cannot be reached the
    submission is allowed: losing the limit is better than losing feedback.
    """
    # The address is only ever stored as a keyed hash.
    address = hmac.new(settings.SECRET_KEY.encode(), client_address(request).encode(), hashlib.sha256).hexdigest()
    try:
        if _count(f"{KEY_PREFIX}:client:{address[:32]}") > settings.FEEDBACK_RATE_LIMIT_PER_CLIENT:
            return False
        return _count(f"{KEY_PREFIX}:all") <= settings.FEEDBACK_RATE_LIMIT_TOTAL
    except Exception as error:
        logger.warning("Feedback rate limit not applied: the cache failed (%s)", type(error).__name__)
        return True
