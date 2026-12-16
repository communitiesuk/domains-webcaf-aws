import time

from django.conf import settings
from django.contrib import auth
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from webcaf.session import session_has_timed_out
from webcaf.webcaf.views.general import SIGNED_OUT_RETURN_SECONDS, TIMED_OUT_SESSION_KEY, provider_logout_url

# Set when a timed-out session is ended, in the empty session that replaces it.
PENDING_SIGN_OUT_SESSION_KEY = "timed_out_sign_out"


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

    What is left is an empty, signed-out session that remembers how to finish the
    sign-out: the provider address to visit, and whether the person was staff.
    """
    is_staff = request.user.is_staff
    logout_url = None if is_staff else provider_logout_url(request)
    auth.logout(request)
    request.session.flush()
    request.session[PENDING_SIGN_OUT_SESSION_KEY] = {"at": time.time(), "provider_url": logout_url, "staff": is_staff}


@never_cache
def session_expired(request):
    """
    Displays the automatic sign-out page, ending a timed-out session first if it is still there.

    The provider session is ended too, so that Sign in again is a fresh sign-in.
    The provider returns the browser to the start page, which sends it back here.

    Someone whose session has not timed out has not been signed out, so they go
    back to where they started. A link to this page must not sign anyone out.
    """
    if request.user.is_authenticated:
        if not session_has_timed_out(request):
            return redirect(signed_in_home(request.user))
        end_timed_out_session(request)

    is_staff = False
    pending = request.session.pop(PENDING_SIGN_OUT_SESSION_KEY, None)
    if pending and time.time() - pending["at"] < SIGNED_OUT_RETURN_SECONDS:
        is_staff = pending["staff"]
        if pending["provider_url"]:
            # An empty session that only remembers the automatic sign-out.
            request.session[TIMED_OUT_SESSION_KEY] = time.time()
            return redirect(pending["provider_url"])

    # Staff still return through Django Admin; its sessions are handled separately (CS-566).
    url = reverse("admin:index") if is_staff else sign_in_url()
    return render(request, "session-timeout.html", context={"sign_in_url": url})
