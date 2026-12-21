import logging
import secrets
import time

from django.conf import settings
from django.contrib import auth
from django.core.cache import caches
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from govuk_onelogin_django.utils import TOKEN_SESSION_KEY

from webcaf.session import PENDING_SIGN_OUT_SESSION_KEY, end_if_timed_out, remember_ended_session
from webcaf.webcaf.views.general import TIMED_OUT_SESSION_KEY, provider_logout_url

logger = logging.getLogger(__name__)

# How long the ID token of a timed-out session is kept so that the automatic sign-out page
# can end the provider session. After this the page is still shown, without the provider step.
PROVIDER_SIGN_OUT_RETENTION = 60 * 60
PROVIDER_SIGN_OUT_CACHE_KEY = "timed-out-provider-sign-out:{handle}"


def provider_sign_out_data(request):
    """
    The least provider_logout_url needs from the session to end the provider session:
    the ID token, and nothing for Internal Access. Access and refresh tokens are never kept.
    """
    if settings.SSO_MODE == "internal-access":
        return {}
    if settings.SSO_MODE == "one-login":
        id_token = (request.session.get(TOKEN_SESSION_KEY) or {}).get("id_token")
        return {TOKEN_SESSION_KEY: {"id_token": id_token}} if id_token else {}
    id_token = request.session.get("oidc_id_token")
    return {"oidc_id_token": id_token} if id_token else {}


def keep_for_provider_sign_out(data):
    """Keep the ID token outside any session, for the retention period only. Returns its handle."""
    if not data:
        return None
    handle = secrets.token_urlsafe(32)
    caches[settings.SESSION_CACHE_ALIAS].set(
        PROVIDER_SIGN_OUT_CACHE_KEY.format(handle=handle), data, timeout=PROVIDER_SIGN_OUT_RETENTION
    )
    return handle


def take_for_provider_sign_out(handle):
    """What was kept under this handle, removed from the store. Empty once used or after the retention period."""
    if not handle:
        return {}
    cache = caches[settings.SESSION_CACHE_ALIAS]
    key = PROVIDER_SIGN_OUT_CACHE_KEY.format(handle=handle)
    data = cache.get(key) or {}
    cache.delete(key)
    return data


def sign_in_url():
    """The configured sign-in journey, so Sign in again never shows the start page."""
    return reverse(settings.LOGIN_URL)


def signed_in_home(user):
    """Where a signed-in person belongs: Django Admin for staff, the dashboard for everyone else."""
    return "admin:index" if user.is_staff else "my-account"


@never_cache
def signed_out(request):
    """
    Confirm a manual sign-out. The page is public and needs no session.
    Someone who is still signed in has not signed out, so they go to their dashboard
    (Django Admin for staff, who have no main-service profile).
    """
    if request.user.is_authenticated:
        return redirect(signed_in_home(request.user))
    return render(request, "signed-out.html", context={"sign_in_url": sign_in_url()})


def end_timed_out_session(request):
    """
    End a timed-out session now, whatever it was asking for, so it is gone from the
    session store at the first refused request and not only when this page is opened.

    What is left is an empty, signed-out session that remembers only that the sign-out
    has to be finished, and whether the person was staff. It holds no token. The ID token
    the provider needs is kept apart, for PROVIDER_SIGN_OUT_RETENTION, under a random handle.
    The provider is not contacted here, so a status request or a refused page does not
    wait for it; this page does that when it is opened.
    """
    is_staff = request.user.is_staff
    ended_session_key = request.session.session_key
    # Logged here, so that every way a session can time out is recorded with its user:
    # a page, a form, a status request, a renewal or the automatic sign-out page.
    logger.info("User %s timed out. Ending the session.", request.user.pk)
    handle = None if is_staff else keep_for_provider_sign_out(provider_sign_out_data(request))
    auth.logout(request)
    request.session.flush()
    pending = {"at": time.time(), "provider_sign_out": handle, "staff": is_staff}
    request.session[PENDING_SIGN_OUT_SESSION_KEY] = pending
    # Another tab or an overlapping request may still send the old cookie.
    remember_ended_session(ended_session_key, pending)


def finish_provider_sign_out(request, pending):
    """The address that ends the provider session of a timed-out session, or None."""
    if pending.get("staff"):
        return None
    provider_session = take_for_provider_sign_out(pending.get("provider_sign_out"))
    if not provider_session and settings.SSO_MODE != "internal-access":
        # The ID token has been used or its retention period has passed.
        return None
    request.session.update(provider_session)
    try:
        return provider_logout_url(request)
    finally:
        for key in provider_session:
            request.session.pop(key, None)


@never_cache
def session_expired(request):
    """
    Displays the automatic sign-out page, ending a timed-out session first if it is still there.

    The provider session is ended too, so that Sign in again is a fresh sign-in.
    The provider returns the browser to the start page, which sends it back here.

    Someone whose session has not timed out has not been signed out, so they go
    back to where they started. A link to this page must not sign anyone out.

    Only a GET finishes the sign-out. A HEAD request, which shows nobody anything, must
    not use it up before the person has seen the page.
    """
    if request.user.is_authenticated:
        if not end_if_timed_out(request):
            return redirect(signed_in_home(request.user))
        end_timed_out_session(request)

    is_staff = False
    pending = request.session.pop(PENDING_SIGN_OUT_SESSION_KEY, None) if request.method == "GET" else None
    if pending:
        # Internal Access needs no token, so however late the person comes back its session is
        # still ended. Other providers need the ID token, which is kept for the retention period.
        is_staff = pending.get("staff", False)
        provider_url = finish_provider_sign_out(request, pending)
        if provider_url:
            # An empty session that only remembers the automatic sign-out.
            request.session[TIMED_OUT_SESSION_KEY] = time.time()
            return redirect(provider_url)

    # Staff still return through Django Admin; its sessions are handled separately (CS-566).
    url = reverse("admin:index") if is_staff else sign_in_url()
    return render(request, "session-timeout.html", context={"sign_in_url": url})
