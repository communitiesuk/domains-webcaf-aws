import time

from django.conf import settings
from django.contrib import auth
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from webcaf.session import session_has_timed_out
from webcaf.webcaf.views.general import TIMED_OUT_SESSION_KEY, provider_logout_url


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


@never_cache
def session_expired(request):
    """
    Ends a timed-out session, then displays the automatic sign-out page.

    The provider session is ended too, so that Sign in again is a fresh sign-in.
    The provider returns the browser to the start page, which sends it back here.

    Someone whose session has not timed out has not been signed out, so they go
    back to where they started. A link to this page must not sign anyone out.
    """
    is_staff = False
    if request.user.is_authenticated:
        is_staff = request.user.is_staff
        if not session_has_timed_out(request):
            return redirect(signed_in_home(request.user))
        logout_url = None if is_staff else provider_logout_url(request)
        auth.logout(request)
        request.session.flush()
        if logout_url:
            # An empty session that only remembers the automatic sign-out.
            request.session[TIMED_OUT_SESSION_KEY] = time.time()
            return redirect(logout_url)

    # Staff still return through Django Admin; its sessions are handled separately (CS-566).
    url = reverse("admin:index") if is_staff else sign_in_url()
    return render(request, "session-timeout.html", context={"sign_in_url": url})
