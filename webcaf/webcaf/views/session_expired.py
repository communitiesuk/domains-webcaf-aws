import time

from django.conf import settings
from django.contrib import auth
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from webcaf.webcaf.views.general import TIMED_OUT_SESSION_KEY, provider_logout_url


def sign_in_url():
    """The configured sign-in journey, so Sign in again never shows the start page."""
    return reverse(settings.LOGIN_URL)


@never_cache
def signed_out(request):
    """
    Confirm a manual sign-out. The page is public and needs no session.
    Someone who is still signed in has not signed out, so they go to their dashboard.
    """
    if request.user.is_authenticated:
        return redirect("my-account")
    return render(request, "signed-out.html", context={"sign_in_url": sign_in_url()})


@never_cache
def session_expired(request):
    """
    Logs out the user if they are authenticated,
    then displays the automatic sign-out page.

    The provider session is ended too, so that Sign in again is a fresh sign-in.
    The provider returns the browser to the start page, which sends it back here.
    """
    # Check if the user is authenticated
    is_staff = False
    if request.user.is_authenticated:
        is_staff = request.user.is_staff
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
